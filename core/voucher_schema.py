"""
core/voucher_schema.py —— check-json 入参契约层（归一 + 校验 + 告警）。

背景（外部复核实测，不是推测）
------------------------------
同一张「一线 / 18+ / 1600 元每晚」的住宿票，三种传法得到三种结论：

  A 三要素平铺在顶层   {"city_tier":"一线","staff_level":"18+","room_rate":1600}
                       → accept 0.892，R040 住宿标准完全没跑（要素被丢弃）
  B 三要素嵌套 options  {"options":{"city_tier":"一线",...}}
                       → flag 0.985，R040 正确命中
  C 包在 extracted 里   {"extracted":{"amount":11300,"lines":[...]}}
                       → 按空凭证判定，返回 R004 + R008 + R009 + R031 假阳性

根因不是规则写错，是**入参契约没有定义**：服务端只读它认识的那几个顶层键，
其余静默丢弃；缺字段则取 CTX_DEFAULTS 的"从严档位"。静默降级比报错危险得多——
调用方以为系统判过了，实际上关键要素根本没进判定链路。

本模块把契约显式化，做四件事
----------------------------
1) 载体探测：input / extracted / voucher / 扁平，四种写法都认，按优先级合并；
2) 要素归位：票据要素（city_tier、room_rate、seat_class…）无论平铺还是嵌套，
   一律收进 options，并在 coerced_options 里留痕，不做事后追悔；
3) 契约校验：关键字段缺失或类型错误 → 返回可机读的 400 错误码，
   宁可让调用方失败，也不按空凭证给一个看起来正常的结论；
4) 一致性告警：金额与分录合计不符、未知字段被忽略、住宿票缺单价等 →
   返回 warnings，让"哪些东西没生效"变成响应里的可见字段。

约定
----
* 只做归一与校验，不产生任何判定；判定仍由 agents/orchestrator.py 完成。
* 不引入第三方依赖（与 app.py 的 stdlib-only 约束一致）。
* 归一后的 voucher 形状与 app.py 原 _check_json 构造的 dict 完全一致，
  因此对下游（orchestrator / rules / roles）是透明替换。
"""

from __future__ import annotations

import re

__all__ = ["SCHEMA_VERSION", "CORE_FIELDS", "normalize_payload", "OPTION_KEYS"]

# 契约版本：调用方可据此判断字段语义是否变化
SCHEMA_VERSION = "1.1.0"

# 顶层合法字段（不在此列且不属于票据要素的键，会在 warnings 里报 UNKNOWN_FIELDS）
CORE_FIELDS = (
    "session_id", "tenant_id", "source", "filename", "content_b64",
    "amount", "subject", "scene", "summary", "date", "lines", "totals",
    "options", "user_directive", "idempotency_key",
    # 票面标识：ERP/OCR 直传的结构化字段。
    # 早先它们不在契约里，会被当成 UNKNOWN_FIELDS 丢弃——而跨凭证查重
    # 恰恰只认 invoice_no，于是"结构化传参"这条主路径上查重永久失效。
    "invoice_no", "invoice_code", "invoice_type", "invoice_date",
    "seller_name", "buyer_name", "user_id",
    # 载体键本身
    "input", "extracted", "voucher", "payload",
)

# 载体优先级：显式声明的凭证体优先于散落在顶层的字段
# extracted（OCR 结果）> input（旧版包装）> voucher（单据对象）> payload（ERP 推送）
_CARRIERS = ("extracted", "input", "voucher", "payload")


def _option_keys():
    """票据要素键集合 = 规则引擎的上下文变量表。

    直接复用 rules.CTX_DEFAULTS，避免两处维护两套字段名而再次漂移。
    延迟导入，避免 core.rules 与本模块在初始化时互相牵扯。
    """
    try:
        from core import rules as _rules
        return set(_rules.CTX_DEFAULTS.keys())
    except Exception:
        return set()


OPTION_KEYS = _option_keys()

# 金额字符串里常见的噪声：千分位、货币符号、单位
_AMOUNT_NOISE = re.compile(r"[,\s¥￥$元人民币]")


def parse_amount(v):
    """金额解析的对外入口（内部就是 `_num`，口径只有一份）。

    API 边界要用它做校验：`amount` 传了却不是数字时必须当场报 400，
    而不是让它流进 `float()` / `sum()` 变成 500，更不能被 `or 0` 吞成 0 元。
    """
    return _num(v)


def _num(v):
    """把金额归一成 float；无法解析返回 None（与 0 区分：没给 vs 给了 0）。"""
    if v is None or v == "" or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = _AMOUNT_NOISE.sub("", v.strip())
        if not s or s in ("-", "+", "."):
            return None
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _text(v):
    if v is None:
        return ""
    return str(v).strip()


def _warn(code, field, message):
    return {"code": code, "field": field, "message": message}


def _err(code, field, message):
    return {"code": code, "field": field, "message": message}


def _flatten_fields(extracted):
    """兼容 OCR 侧两种形状：
         {"amount": 11300, ...}                     直给键值
         {"fields": [{"name":"amount","value":...}]} 字段列表
    字段列表展开为键值，冲突时以显式键为准。
    """
    out = dict(extracted or {})
    fields = out.get("fields")
    if isinstance(fields, (list, tuple)):
        for f in fields:
            if isinstance(f, dict) and f.get("name") and f["name"] not in out:
                out[f["name"]] = f.get("value")
    out.pop("fields", None)
    return out


def norm_lines(lines, strict=False):
    """分录归一。返回 (rows, error)。

    容忍三种写法：
      {"debit":100,"credit":0}      标准借贷
      {"amount":100}                单边金额，按借方处理
      {"summary":"x"}               只有摘要（金额记 0，交由 R008/R009 判定）

    strict=True 供 **API 边界**使用（上传入口直接把这份数据交给引擎求和时）：
    显式给了 debit/credit/amount 却解析不出数字，返回错误而不是静默归零。
    静默归零的后果不是"少判一条"，而是把一张"科目名填进金额位"的票
    变成 0 元平衡凭证——借贷都 0、R001 通过、结论看着正常，其实全错。
    非严格模式保留原行为（check-json 的历史载体里有大量兼容写法）。
    """
    if lines is None:
        return [], None
    if not isinstance(lines, (list, tuple)):
        return None, _err("BAD_LINES", "lines",
                          "lines 必须是数组，收到 %s" % type(lines).__name__)
    rows = []
    for i, raw in enumerate(lines):
        if not isinstance(raw, dict):
            return None, _err("BAD_LINES", "lines[%d]" % i,
                              "分录必须是对象，收到 %s" % type(raw).__name__)
        row = dict(raw)
        d = _num(raw.get("debit"))
        c = _num(raw.get("credit"))
        if d is None and c is None:
            a = _num(raw.get("amount"))
            if a is not None:
                # 单边金额：会计习惯把金额写在借方；负数保持原值（红字冲销同侧）
                d, c = a, 0.0
            elif strict:
                given = [k for k in ("debit", "credit", "amount")
                         if raw.get(k) not in (None, "")]
                if given:
                    return None, _err(
                        "BAD_LINE_AMOUNT", "lines[%d]" % i,
                        "分录金额必须是数字：%s 收到 %s（科目名等名称类字符串不能填在金额位）"
                        % ("/".join(given),
                           ", ".join("%s=%r" % (k, raw.get(k)) for k in given)))
        row["summary"] = _text(raw.get("summary") or raw.get("desc")
                               or raw.get("description") or "")
        row["debit"] = d or 0.0
        row["credit"] = c or 0.0
        rows.append(row)
    return rows, None


def _looks_like_lodging(scene, summary):
    s = "%s %s" % (_text(scene), _text(summary))
    return any(k in s for k in ("住宿", "酒店", "房费", "宾馆", "hotel", "房晚"))


_LODGING_WORDS = ("住宿", "酒店", "房费", "宾馆", "hotel", "房晚")
# 一行里同时出现这些词，说明是"交通住宿费"这类合并行，不是独立的住宿票
_OTHER_WORDS = ("交通", "机票", "航班", "高铁", "火车", "打车", "出租",
                "餐", "补助", "补贴", "油费", "过路")


def _lodging_only(rows, amount):
    """整单是否就是一张住宿票（而不是差旅混合报销）。

    混合报销（交通 1200 + 住宿 1600 + 餐补 400）整单不填 room_rate 是合理的：
    住宿只是其中一行。早先只看场景/摘要是否含住宿词，于是每一笔差旅报销都会
    收到"请补 options.room_rate"的告警——真该补的那张反而被噪声淹掉。
    """
    if not rows:
        return True
    lod = []
    for r in rows:
        txt = str(r.get("summary") or "") + str(r.get("subject") or "")
        if not any(w in txt for w in _LODGING_WORDS):
            continue
        if any(w in txt for w in _OTHER_WORDS):
            continue          # 合并行，不计入
        lod.append(r)
    if len(lod) != 1:
        return False
    try:
        amt = abs(float(lod[0].get("debit") or 0)) or abs(float(lod[0].get("credit") or 0))
        return abs(amt - abs(float(amount or 0))) <= 0.01
    except Exception:
        return False


def normalize_payload(data):
    """把任意写法的 check-json 请求体归一为内部 voucher。

    返回 dict：
      ok             bool   是否通过契约校验
      schema_version str
      voucher        dict   归一后的凭证（ok=False 时为 None）
      carrier        str    实际采用的载体名（extracted/input/voucher/payload/flat）
      coerced_options list  从顶层搬进 options 的字段名（留痕，不静默）
      warnings       list   [{code, field, message}]
      errors         list   [{code, field, message}]
      ignored_fields list   被忽略的未知顶层字段
    """
    warnings, errors = [], []

    if not isinstance(data, dict) or not data:
        return {
            "ok": False, "schema_version": SCHEMA_VERSION, "voucher": None,
            "carrier": None, "coerced_options": [], "ignored_fields": [],
            "warnings": warnings,
            "errors": [_err("EMPTY_PAYLOAD", "", "请求体为空或不是 JSON 对象")],
        }

    # ---- 1) 载体探测与合并 ----
    flat = {k: v for k, v in data.items() if k not in _CARRIERS}
    carrier_name = "flat"
    body = {}
    for key in _CARRIERS:
        cand = data.get(key)
        if isinstance(cand, dict) and cand:
            merged = _flatten_fields(cand)
            # 载体优先：载体里的键覆盖顶层同名键（载体是显式声明的凭证体）
            body.update({k: v for k, v in merged.items() if k not in body})
            if carrier_name == "flat":
                carrier_name = key
    # 顶层字段补充载体未提供的键（session_id / tenant_id 等通常就在顶层）
    for k, v in flat.items():
        body.setdefault(k, v)

    if not body:
        return {
            "ok": False, "schema_version": SCHEMA_VERSION, "voucher": None,
            "carrier": carrier_name, "coerced_options": [], "ignored_fields": [],
            "warnings": warnings,
            "errors": [_err("NO_VOUCHER_BODY", "",
                            "未找到凭证体：请把字段放在顶层，或放进 input / extracted / voucher 之一")],
        }

    # ---- 2) 要素归位：平铺的票据要素收进 options ----
    opts = {}
    if isinstance(body.get("options"), dict):
        opts.update(body["options"])
    coerced = []
    for k in list(body.keys()):
        if k in OPTION_KEYS and k not in ("amount", "subject", "scene", "summary", "date", "lines"):
            if k not in opts:
                opts[k] = body[k]
                coerced.append(k)
            body.pop(k)

    # ---- 3) 字段归一 ----
    rows, line_err = norm_lines(body.get("lines"))
    if line_err:
        errors.append(line_err)
        rows = []

    debit_sum = sum(float(r.get("debit") or 0) for r in rows)
    credit_sum = sum(float(r.get("credit") or 0) for r in rows)

    amount = _num(body.get("amount"))
    if amount is None:
        # 没给票面金额时，从分录推：取借贷两侧较大值（红字全负同样成立）
        if rows:
            amount = max(debit_sum, credit_sum)
        else:
            amount = 0.0

    subject = _text(body.get("subject"))
    summary = _text(body.get("summary"))
    if not summary:
        for r in rows:
            if r.get("summary"):
                summary = r["summary"]
                break

    # 科目只给了编码（"account": "6602"）时按账套编码表反查名称。
    # 不反查的话 subject 为空，R004 会把一张正常凭证判成"缺少会计科目"。
    subject_from_code = ""
    if not subject and rows:
        try:
            from core import coa as _coa
            for r in rows:
                nm = _coa.from_code(r.get("account") or r.get("account_code"))
                if nm:
                    subject = nm
                    subject_from_code = nm
                    break
        except Exception:
            subject_from_code = ""
        if subject_from_code:
            warnings.append(_warn(
                "SUBJECT_FROM_ACCOUNT", "subject",
                "未提供科目名称，已按分录科目编码反查为「%s」" % subject_from_code))

    scene = _text(body.get("scene")) or "expense"
    totals = body.get("totals") if isinstance(body.get("totals"), dict) else {}
    if totals:
        td, tc = _num(totals.get("debit")), _num(totals.get("credit"))
        if td is not None and rows and abs(td - debit_sum) > 0.01:
            warnings.append(_warn(
                "TOTALS_MISMATCH", "totals.debit",
                "totals.debit=%s 与分录借方合计 %s 不一致" % (td, debit_sum)))
        if tc is not None and rows and abs(tc - credit_sum) > 0.01:
            warnings.append(_warn(
                "TOTALS_MISMATCH", "totals.credit",
                "totals.credit=%s 与分录贷方合计 %s 不一致" % (tc, credit_sum)))

    # ---- 4) 契约校验 ----
    raw_amount = body.get("amount")
    if raw_amount is not None and _num(raw_amount) is None:
        errors.append(_err("BAD_AMOUNT", "amount",
                           "amount 无法解析为数字：%r" % (raw_amount,)))

    empty = (abs(amount) < 1e-9 and abs(debit_sum) < 1e-9
             and abs(credit_sum) < 1e-9 and not rows)
    if empty:
        errors.append(_err("EMPTY_VOUCHER", "",
                           "凭证为空：amount、lines 全为 0/空。请至少提供金额或一条分录"))

    # ---- 5) 一致性告警（不阻断，但必须可见）----
    if rows and amount and abs(amount) > 1e-9:
        base = max(abs(debit_sum), abs(credit_sum))
        if base > 1e-9 and abs(abs(amount) - base) > 0.01:
            warnings.append(_warn(
                "AMOUNT_MISMATCH", "amount",
                "票面金额 %s 与分录合计 %s 不一致，可能漏记税额或分录取值错误"
                % (amount, round(base, 2))))

    if not subject:
        warnings.append(_warn(
            "SUBJECT_MISSING", "subject",
            "未提供会计科目，将由规则 R004（科目缺失）判定并转人工"))

    # 分录只写单侧：借贷必然不平，R001 会拦下。这里提前说清"缺的是哪一侧"，
    # 否则调用方只会看到一句"借贷不平衡"，不知道该补什么。
    if rows:
        if abs(debit_sum) > 1e-9 and abs(credit_sum) < 1e-9:
            warnings.append(_warn(
                "SINGLE_SIDED_LINES", "lines",
                "分录只有借方（合计 %s）没有贷方，借贷必不平；请补对方分录" % round(debit_sum, 2)))
        elif abs(credit_sum) > 1e-9 and abs(debit_sum) < 1e-9:
            warnings.append(_warn(
                "SINGLE_SIDED_LINES", "lines",
                "分录只有贷方（合计 %s）没有借方，借贷必不平；请补对方分录" % round(credit_sum, 2)))

    # 住宿票缺单价：R040 会因为 room_rate=0 而恒不命中，必须显式说明。
    # 只对"整单就是一张住宿票"告警——混合差旅报销不该收到这条（见 _lodging_only）。
    if _looks_like_lodging(scene, summary) and _lodging_only(rows, amount):
        rr = _num(opts.get("room_rate"))
        if rr is None or rr <= 0:
            warnings.append(_warn(
                "LODGING_RATE_MISSING", "options.room_rate",
                "识别为住宿票但未提供 room_rate（每晚单价），"
                "住宿标准规则 R040 无法判定——请补 options.room_rate 与 city_tier/staff_level"))

    # 未知顶层字段：明确告诉调用方"这些键不会生效"
    known = set(CORE_FIELDS) | OPTION_KEYS | {"totals", "options"}
    ignored = sorted(k for k in data.keys() if k not in known)
    if ignored:
        warnings.append(_warn(
            "UNKNOWN_FIELDS", ",".join(ignored[:8]),
            "以下字段不属于契约、不会参与判定：%s" % ", ".join(ignored[:8])))

    if coerced:
        warnings.append(_warn(
            "OPTIONS_COERCED", ",".join(coerced[:8]),
            "以下票据要素已从顶层自动归位到 options：%s" % ", ".join(coerced[:8])))

    ok = not errors
    voucher = None
    if ok:
        voucher = {
            "amount": amount,
            "subject": subject,
            "date": _text(body.get("date")),
            "summary": summary,
            "scene": scene,
            "lines": rows,
            "options": opts,
            "filename": _text(data.get("filename") or body.get("filename")),
        }
        # ---- 契约层声明的其余字段必须原样带到判定层 ----
        # 这里原先是一张写死的键表。于是 CORE_FIELDS 里后来新增的字段
        # （invoice_no / user_directive / user_id …）会出现一种最难查的状态：
        # 契约校验通过、也不进 ignored_fields、warnings 里一个字都没有，
        # 但组装 voucher 时被静默丢掉 —— 表现是"字段合法，但永远不生效"。
        # invoice_no 就这样让跨凭证查重在主路径上失效过一轮；
        # user_directive 同理，越界指令守卫拿不到文本，形同虚设。
        # 现在改为按 CORE_FIELDS 白名单整体透传，新增字段自动生效。
        for _k in CORE_FIELDS:
            if _k in _CARRIERS or _k in ("amount", "subject", "date", "summary",
                                         "scene", "lines", "options", "filename",
                                         "content_b64"):
                continue
            if _k in body and body[_k] not in (None, "", [], {}):
                voucher[_k] = body[_k]

    return {
        "ok": ok,
        "schema_version": SCHEMA_VERSION,
        "voucher": voucher,
        "carrier": carrier_name,
        "coerced_options": coerced,
        "ignored_fields": ignored,
        "warnings": warnings,
        "errors": errors,
    }
