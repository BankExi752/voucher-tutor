# -*- coding: utf-8 -*-
"""
账务合规内核网关（Kernel = 仓颉实现的 ledger-core，独立进程，127.0.0.1:5099）

为什么单独一层网关，而不是把合规校验直接写进 Python：
  四项硬性合规（字号连续 / 期间锁定 / 制单≠审核 / 辅助核算）需要一个
  「唯一的记账权威」。如果校验散落在 Python 各处，就会出现两套判定标准，
  也就是「一屏两套数」那类事故。内核负责判定，网关只负责翻译与状态上报。

三条不可合并的状态（合并任意两条都会出事）：
  accepted=True            内核收下了，有凭证号
  accepted=False + code   内核明确拒绝（期间锁定 / 自审 / 不平…），附机读码
  kernel_down=True         内核没响应 —— 这既不是「合规通过」也不是「合规拒绝」

模式（环境变量 VT_LEDGER_GATE）：
  off      完全不调用内核
  shadow   调用并记录结果，但绝不阻断（默认）。用途：先看清会被拦什么再强制
  enforce  内核拒绝即拒绝；内核不可用也拒绝（fail closed）

为什么 enforce 下内核不可用要拒绝：
  「不确定」不能当作「没问题」。合规闸门失效时放行，等于闸门不存在。
"""
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:5099"


def _mode():
    m = (os.environ.get("VT_LEDGER_GATE") or "shadow").strip().lower()
    return m if m in ("off", "shadow", "enforce") else "shadow"


def _base():
    return (os.environ.get("VT_LEDGER_URL") or DEFAULT_BASE).rstrip("/")


def mode():
    """当前闸门模式（公开接口，供调用方决定是否阻断）。"""
    return _mode()


def _timeout():
    try:
        return float(os.environ.get("VT_LEDGER_TIMEOUT") or 8.0)
    except Exception:
        return 8.0


def _call(path, payload=None, method=None, timeout=None):
    """返回 (http_code, body_dict, err_str, elapsed_ms)。

    http_code=0 表示根本没连上（连接失败/超时），此时 err_str 非空。
    绝不把「没连上」伪装成任何一个合规结论。
    """
    url = _base() + path
    t0 = time.time()
    data = None
    headers = {}
    m = method or ("GET" if payload is None else "POST")
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=m)
    try:
        with urllib.request.urlopen(req, timeout=timeout or _timeout()) as r:
            raw = r.read().decode("utf-8")
            ms = int((time.time() - t0) * 1000)
            try:
                return r.status, (json.loads(raw) if raw else {}), "", ms
            except Exception:
                return r.status, {"raw": raw}, "响应非 JSON", ms
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        ms = int((time.time() - t0) * 1000)
        try:
            return e.code, json.loads(raw), "", ms
        except Exception:
            return e.code, {"raw": raw}, "响应非 JSON", ms
    except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as e:
        ms = int((time.time() - t0) * 1000)
        return 0, {}, "%s: %s" % (type(e).__name__, str(e)[:160]), ms
    except Exception as e:
        ms = int((time.time() - t0) * 1000)
        return 0, {}, "%s: %s" % (type(e).__name__, str(e)[:160]), ms


# ------------------------------------------------------------------ 字段映射

_PERIOD_RE = re.compile(r"^(\d{4})-(\d{2})")


def period_of(item):
    """推导会计期间，返回 (period, source)。

    source 的取值只有三种，必须原样往外传，不能丢：
      payload.date  票据日期（最可信，会计上的原始依据）
      created_at    建单时间回退（票据日期缺失时用，等同「以制单日为记账日」）
      ""            推不出来

    为什么必须把 source 传出去：
      2026-11 实测生产库 916 张审批单里 883 张 payload.date 是空串。
      如果悄悄用建单时间兜底、又不标注，事后所有人都会以为那是票据日期——
      「同一数字有两种含义」，正是最难查的那类账务事故。
    """
    pl = item.get("payload") or {}
    d = str(pl.get("date") or "").strip()
    m = _PERIOD_RE.match(d)
    if m:
        mm = int(m.group(2))
        if 1 <= mm <= 12:
            return "%s-%s" % (m.group(1), m.group(2)), "payload.date"

    ca = item.get("created_at")
    if ca:
        try:
            t = time.gmtime(float(ca))
            return "%04d-%02d" % (t.tm_year, t.tm_mon), "created_at"
        except Exception:
            pass
    return "", ""


def maker_of(item):
    """制单人。

    这个系统里自动提交的凭证 history[0].by 就是 "system"，
    照实返回 "system"；伪造一个假姓名会让「制单≠审核」变成假命题。
    """
    pl = item.get("payload") or {}
    uid = pl.get("user_id")
    if uid:
        return "user:%s" % uid
    for step in (item.get("history") or []):
        if isinstance(step, dict) and step.get("action") == "submitted" and step.get("by"):
            return str(step["by"])
    for step in (item.get("history") or []):
        if isinstance(step, dict) and step.get("by"):
            return str(step["by"])
    return ""


def lines_of(item):
    """把 payload.lines 映射成内核的 lines。

    刻意不补默认值：科目为空就让内核报 MISSING_SUBJECT，
    金额缺失就让内核报 ZERO_AMOUNT。在这里塞默认值等于静默改账。
    """
    pl = item.get("payload") or {}
    src = pl.get("lines") or pl.get("entries") or []
    out = []
    for ln in src:
        if not isinstance(ln, dict):
            continue
        subj = ln.get("subject")
        if subj is None or str(subj).strip() == "":
            subj = ln.get("account") or ""          # 少数历史单据用 account 字段
        out.append({
            "summary": ln.get("summary") or "",
            "subject": str(subj or ""),
            "debit": ln.get("debit") or 0,
            "credit": ln.get("credit") or 0,
        })
    return out


# ------------------------------------------------ 拒绝归因（逐行复刻内核规则）


def _cents(x):
    """复刻 store.cj:193 的 toCents = Int64(round(x * 100.0))。

    刻意不用 Python 的 round()：它走银行家舍入，round(2.665 * 100) 得 266，
    与「四舍五入远离零」在 .5 边界上分道扬镳。后果不是"报个错"，而是
    我拿着"差 1 分"的假不平衡去怀疑真实数据，再让人去改一张本来没错的单。
    """
    try:
        v = float(x or 0)
    except (TypeError, ValueError):
        return 0
    if v >= 0:
        return int(v * 100.0 + 0.5)
    return -int(-v * 100.0 + 0.5)


def _yuan(c):
    return "%.2f" % (c / 100.0)


def diagnose(item):
    """逐行复刻内核 requireLinesValid（rules.cj:340-424），返回全量问题清单。

    为什么给全量、而不是像内核那样只报第一个：
      内核是 fail-fast，命中就返回。人照着修一个、重试、再撞下一个 ——
      一张红冲单（科目全空 + 金额为负）要修两轮才看得到"红冲该单独做凭证"。
      内核必须 fail-fast（它要守住记账动作），但给人看的清单应当一次列全。

    为什么返回的是复刻结果、而不是直接问内核：
      问内核要真的调 /v1/voucher/check，那是写操作（会落盘、会占号），
      为了"看一眼错在哪"去写账，比不看更糟。

    因此调用方必须校验 code 与内核实际返回一致：
      本函数是复刻，不是权威。不一致时按"定位失败"处理，
      绝不能拿复刻出来的行号去指导人改账 —— 那比不给行号更危险。
    """
    ls = lines_of(item)
    if not ls:
        return {"code": "EMPTY_LINES", "first_index": 0, "line_count": 0,
                "issues": [{"code": "EMPTY_LINES", "index": 0, "fix_kind": "rebuild",
                            "message": "这张单据没有分录明细"}],
                "totals": {"debit": "0.00", "credit": "0.00", "diff": "0.00"}}

    issues = []
    d = 0
    c = 0
    first = None                      # (code, 行号) 按内核顺序的第一个
    for i, l in enumerate(ls):
        n = i + 1
        sub = str(l.get("subject") or "").strip()
        dv = _cents(l.get("debit"))
        cv = _cents(l.get("credit"))
        d += dv
        c += cv
        # 同行内按内核顺序排列：科目 -> 双向 -> 双零 -> 负数
        hit = []
        if not sub:
            hit.append(("MISSING_SUBJECT", "subject", "第 %d 行没有会计科目" % n))
        if dv != 0 and cv != 0:
            hit.append(("BOTH_SIDES", "line",
                        "第 %d 行借贷同时有金额（借 %s / 贷 %s），一行只能记一个方向"
                        % (n, _yuan(dv), _yuan(cv))))
        if dv == 0 and cv == 0:
            hit.append(("ZERO_LINE", "line",
                        "第 %d 行借贷都是 0，这一行不构成分录；给它填科目也过不了闸门"
                        % n))
        if dv < 0 or cv < 0:
            hit.append(("NEGATIVE_AMOUNT", "reverse",
                        "第 %d 行金额为负数（借 %s / 贷 %s），属红字冲销"
                        % (n, _yuan(dv), _yuan(cv))))
        for cd, kind, msg in hit:
            issues.append({"code": cd, "index": n, "fix_kind": kind,
                           "message": msg,
                           "summary": str(l.get("summary") or "")[:40],
                           "debit": _yuan(dv), "credit": _yuan(cv)})
        if first is None and hit:
            first = (hit[0][0], n)

    # 合计级检查：内核在跑完逐行循环之后才做，顺序是 零额 -> 不平 -> 自我对冲
    if first is None:
        if d == 0:
            first = ("ZERO_AMOUNT", 0)
            issues.append({"code": "ZERO_AMOUNT", "index": 0, "fix_kind": "amount",
                           "message": "全部分录合计为 0（借方合计 %s 元），凭证金额不得为 0"
                                      % _yuan(d)})
        elif d != c:
            first = ("UNBALANCED", 0)
            gap = d - c
            # 判「缺对手方行」还是「金额不等」：只有一侧有分录，就永远不可能平，
            # 这不是"把数字改对"能解决的，必须补一整行。
            one_sided = (d > 0 and c == 0) or (c > 0 and d == 0)
            if one_sided:
                miss = "贷方" if c == 0 else "借方"
                kind = "line"
                msg = ("借贷不平：借方 %s 元、贷方 %s 元，差 %s 元。"
                       "全单根本没有%s分录 —— 缺的是一整行，不是某个数字。"
                       % (_yuan(d), _yuan(c), _yuan(abs(gap)), miss))
            else:
                kind = "amount"
                msg = ("借贷不平：借方 %s 元、贷方 %s 元，差 %s 元。"
                       "两侧分录都在，是其中某一行金额填错了。"
                       % (_yuan(d), _yuan(c), _yuan(abs(gap))))
            issues.append({"code": "UNBALANCED", "index": 0, "fix_kind": kind,
                           "message": msg})
        else:
            # R5 自我对冲（rules.cj:394-421）。按行序首次出现的科目比对，
            # 与内核外层 while 的顺序一致。
            agg = {}
            for l in ls:
                s = str(l.get("subject") or "").strip()
                slot = agg.setdefault(s, [0, 0])
                slot[0] += _cents(l.get("debit"))
                slot[1] += _cents(l.get("credit"))
            for s, (sd, sc) in agg.items():
                if sd > 0 and sc > 0 and sd == sc:
                    first = ("SELF_OFFSETTING", 0)
                    issues.append({"code": "SELF_OFFSETTING", "index": 0,
                                   "fix_kind": "subject",
                                   "message": ("科目「%s」借贷各 %s 元，等额对冲、净额为零："
                                               "借贷是平的，但这一科目等于没记账"
                                               % (s, _yuan(sd)))})
                    break

    return {"code": (first[0] if first else ""),
            "first_index": (first[1] if first else 0),
            "issues": issues,
            "line_count": len(ls),
            "totals": {"debit": _yuan(d), "credit": _yuan(c), "diff": _yuan(d - c)}}


def aux_of(item):
    """辅助核算维度。

    只搬运调用方真实提供的维度，不替用户编造部门/项目。
    生产侧 payload 目前不带 aux —— 这意味着 R4 在这里是「传了才校验」，
    不是「替所有凭证凭空生成维度」。这一点必须在文档里说清。
    """
    pl = item.get("payload") or {}
    aux = pl.get("aux")
    if isinstance(aux, dict) and aux:
        return dict(aux)
    return None


def build_payload(item, checker=""):
    """审批单 -> 内核入账报文。返回 (payload, precheck_error)。"""
    sid = item.get("session_id") or ""
    period, psrc = period_of(item)
    if not period:
        return None, {
            "code": "MISSING_PERIOD",
            "message": "审批单既无票据日期、也无法从建单时间推导会计期间；不猜当前月",
            "field": "payload.date",
        }
    ls = lines_of(item)
    if not ls:
        return None, {
            "code": "EMPTY_LINES",
            "message": "审批单没有分录明细，无法入账",
            "field": "payload.lines",
        }
    body = {
        "session_id": sid,
        "maker": maker_of(item),
        "period": period,
        "summary": item.get("summary") or "",
        "lines": ls,
        # 期间来源随报文一起走，内核与前端都能看到这张凭证的期间是怎么来的
        "period_source": psrc,
    }
    aux = aux_of(item)
    if aux:
        body["aux"] = aux
    return body, None


# ------------------------------------------------------------------ 主入口

def post_voucher(item, checker=""):
    """把一张审批单记进账务内核。

    返回 dict，字段含义固定：
      mode          当前模式
      accepted      True=内核已收下
      code          内核机读错误码（accepted=False 时必有）
      message       人可读说明
      voucher_no    凭证字号（accepted=True 时）
      voucher_id    内核内部 id
      kernel_down   内核不可达（与「拒绝」严格区分）
      blocked       本次是否真的阻断了业务动作（仅 enforce 且不通过时为 True）
      elapsed_ms    耗时
    """
    mode = _mode()
    out = {"mode": mode, "accepted": False, "code": "", "message": "",
           "voucher_no": "", "voucher_id": "", "kernel_down": False,
           "blocked": False, "elapsed_ms": 0, "precheck": "", "period": "",
           "period_source": ""}
    if mode == "off":
        out["code"] = "GATE_OFF"
        out["message"] = "合规闸门已关闭（VT_LEDGER_GATE=off），本次未做任何校验"
        return out

    body, perr = build_payload(item, checker)
    if perr:
        # 报文都拼不出来 = 输入不完整。这不是内核的问题，但同样不能入账。
        out["code"] = perr["code"]
        out["message"] = perr["message"]
        out["precheck"] = perr.get("field", "")
        out["blocked"] = (mode == "enforce")
        return out

    out["period"] = body["period"]
    out["period_source"] = body.get("period_source", "")
    code, resp, err, ms = _call("/v1/voucher/post", body)
    out["elapsed_ms"] = ms

    if code == 0:
        out["kernel_down"] = True
        out["code"] = "LEDGER_UNAVAILABLE"
        out["message"] = ("账务内核不可达，无法判定合规性：%s" % err)
        # enforce 下「不确定」不能当作「没问题」
        out["blocked"] = (mode == "enforce")
        return out

    if code == 200 and resp.get("ok"):
        v = resp.get("voucher") or {}
        out["accepted"] = True
        out["voucher_no"] = v.get("voucher_no") or ""
        out["voucher_id"] = v.get("voucher_id") or ""
        out["idempotent_replay"] = bool(resp.get("idempotent_replay"))
        out["message"] = ("已入账，凭证号 %s" % out["voucher_no"]) if out["voucher_no"] else "已入账"
        return out

    # 内核明确拒绝
    out["code"] = resp.get("code") or ("HTTP_%d" % code)
    out["message"] = resp.get("message") or ("内核拒绝，HTTP %d" % code)
    out["detail"] = resp.get("detail") or resp.get("field") or ""
    out["blocked"] = (mode == "enforce")
    return out


def health():
    """内核健康：返回 (ok, info)。readonly=true 时 ok=False（只读=不能记账）。"""
    code, resp, err, ms = _call("/health", timeout=3.0)
    info = {"reachable": code != 0, "http_code": code, "elapsed_ms": ms,
            "error": err, "readonly": None, "vouchers": None, "data_path": None}
    if code == 0:
        return False, info
    info["readonly"] = resp.get("readonly")
    info["vouchers"] = resp.get("vouchers")
    info["data_path"] = resp.get("data_path")
    info["readonly_reason"] = resp.get("readonly_reason") or ""
    ok = (code == 200 and resp.get("ok") is True and resp.get("readonly") is False)
    return ok, info


def verify_continuity(period):
    return _call("/v1/verify/continuity", {"period": period})


def verify_audit():
    return _call("/v1/verify/audit", {})


def status():
    """给前端/运维看的闸门状态。"""
    mode = _mode()
    ok, info = health()
    return {
        "mode": mode,
        "base": _base(),
        "kernel_ok": ok,
        "kernel": info,
        "semantics": {
            "off": "不调用内核",
            "shadow": "调用并记录，但不阻断（当前默认）",
            "enforce": "内核拒绝即拒绝；内核不可用也拒绝（fail closed）",
        },
        "note": "accepted / code / kernel_down 是三件不同的事，不合并",
    }
