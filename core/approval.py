"""
core/approval.py —— 审批流转（会计初审 → 主管复审 → 财务总监终审）。

设计目标（面向财务中心真实使用）：
1. **持久化**：待办与流转记录落盘，进程重启不丢（原来只在内存 dict，服务器一重启就没了）
2. **权限分档**：按华为审批权限表自动判定该笔需要哪一级审批
   - 国内出差 5000 元以下 → 部门负责人；5000 元以上 → 分管领导
   - 国际出差 10000 元以下 → 部门负责人；10000 元以上 → 分管领导 + 财务总监
   - 招待费 单笔超 5000 元 → 分管副总裁；超 5 万元 → 办公会（刚性上限）
3. **三级节点**：部门初审（真实性/合理性）→ 财务复核（票据合规/标准符合）→ 分管领导终审（超标准决策）
4. **超时视同同意**：华为电子审批时限机制——超时未审批自动流转并记录责任提示
5. **退回补正**：票据不合规退回并附《整改通知书》，需在 3 个工作日内补充材料
6. **全程留痕**：每次流转写审计链，可导出核验
"""
import json
import os
import sys
import time
import traceback

import config

# 三级审批节点
STAGES = [
    {"key": "accountant", "name": "会计初审", "duty": "核对凭证真实性与业务合理性",
     "ask": "请核对：业务是否真实发生、金额是否与单据一致、事由描述是否清楚"},
    {"key": "supervisor", "name": "主管复审", "duty": "复核标准符合性与票据合规性",
     "ask": "请复核：是否超出费用标准、票据要件是否齐全、审批层级是否正确"},
    {"key": "cfo", "name": "财务总监终审", "duty": "对超标准与特殊情形作最终决策",
     "ask": "请终审：本笔支出是否超标准或属特殊情形，是否批准"},
]

# 华为审批权限表（金额单位：元）
APPROVAL_MATRIX = [
    {"scope": "国内差旅", "field": "amount", "limit": 5000,
     "below": ["accountant", "supervisor"], "above": ["accountant", "supervisor", "cfo"],
     "note": "国内出差 5000 元以下由部门负责人审批，5000 元以上由分管领导审批"},
    {"scope": "国际差旅", "field": "amount", "limit": 10000,
     "below": ["accountant", "supervisor"], "above": ["accountant", "supervisor", "cfo"],
     "note": "国际出差 10000 元以下由部门负责人审批，10000 元以上由分管领导及财务总监审批"},
    {"scope": "业务招待", "field": "amount", "limit": 5000,
     "below": ["accountant", "supervisor"], "above": ["accountant", "supervisor", "cfo"],
     "note": "单笔招待费超过 5000 元须事前报分管副总裁审批；超过 5 万元属刚性上限事项，须经办公会审批"},
]

# 审批时效（小时）：超时系统会标记为「已超期」，并按制度推送催办
SLA_HOURS = {"accountant": 2, "supervisor": 4, "cfo": 8}
SLA_NOTE = "审批时效按岗设置：会计初审 2 小时、主管复审 4 小时、财务总监终审 8 小时；" \
           "超期单据自动进入催办队列，并按制度规则判断是否视为同意。"

RIGID_LIMIT = 50000          # 招待费刚性上限（办公会审批）
PAYMENT_DAYS = 3             # 财务审核通过后 3 个工作日内付款
RECTIFY_DAYS = 3             # 退回补正 3 个工作日
APPROVAL_TIMEOUT = 3 * 86400  # 审批超时（秒）：超时视同同意


def _path():
    return config.DATA_DIR + "/approvals.json"


# ---------------------------------------------------------------------------
# 逐行科目判定 —— 补科目与闸门提示共用的唯一判定处
#
# 为什么必须有「方向」这一维：
#   借方记「这笔钱花在什么上」（管理费用 / 差旅费），
#   贷方记「这笔钱从哪出」（银行存款 / 库存现金 / 应付账款）。
#   系统算出的费用科目建议只属于借方。若对每一行空格都塞同一个建议，
#   「借 管理费用-差旅费 / 贷 管理费用-差旅费」也能补出来 —— 借贷相平，
#   内核只查「有没有科目」，这张语义上等于没记账的凭证会被静默收下。
# ---------------------------------------------------------------------------
_FUND_CANDIDATES = ("银行存款", "库存现金", "其他货币资金", "应付账款", "其他应付款")


def _line_side(ln):
    """借 / 贷 / 不定。两侧同时有值或都为零时返回空串 —— 不猜。"""
    try:
        d = float(ln.get("debit") or 0)
        c = float(ln.get("credit") or 0)
    except (TypeError, ValueError):
        return ""
    if d > 0 and c == 0:
        return "debit"
    if c > 0 and d == 0:
        return "credit"
    return ""


def _coa_module():
    """科目表。取不到就返回 None，调用方按「无法判定」处理，不按「没问题」处理。"""
    try:
        from core import coa as _c
        return _c
    except Exception:
        pass
    try:
        import coa as _c
        return _c
    except Exception:
        return None


def _summary_subject(ln):
    """行摘要本身就写着科目名时，把它搬进科目栏。

    这是**转写**不是**发明**：摘要「银行存款」是人打的字，挪到科目栏
    只是换个格子放，没有替人做新判断。只认账套白名单里存在的科目 ——
    「付款」「对应费用」「合计」这类占位词不在白名单，抄过去等于
    递给内核一个假科目。
    """
    txt = str(ln.get("summary") or "").strip()
    if not txt:
        return ""
    c = _coa_module()
    if c is None:
        return ""
    try:
        if not c.is_known(txt):
            return ""
        return c.normalize(txt)
    except Exception:
        return ""


def resolve_line_subjects(item, assigns=None):
    """逐行回答：这一行该填什么、能不能自动定、为什么。

    返回 list（与分录同序，只含科目为空的行）：
      index / side / subject / source / reason / summary / candidates
    subject 为空表示「系统不代为猜测」，reason 说明为什么。
    """
    item = item or {}
    pl = item.get("payload") or {}
    lines = pl.get("lines")
    if not isinstance(lines, list) or not lines:
        lines = pl.get("entries")
    if not isinstance(lines, list):
        return []

    sugg = []
    for s in (item.get("suggestions") or []):
        if isinstance(s, dict) and s.get("subject"):
            sugg.append(str(s["subject"]))
    top = str(item.get("subject") or "").strip()

    want = {}
    for a in (assigns or []):
        if not isinstance(a, dict):
            continue
        try:
            want[int(a.get("index"))] = (str(a.get("subject") or "").strip(),
                                         str(a.get("source") or "manual"))
        except (TypeError, ValueError):
            continue

    out = []
    for i, ln in enumerate(lines):
        if not isinstance(ln, dict):
            continue
        if str(ln.get("subject") or ln.get("account") or "").strip():
            continue
        side = _line_side(ln)
        if side == "credit":
            cands = [{"subject": s} for s in _FUND_CANDIDATES]
        else:
            cands = [{"subject": s} for s in sugg[:3]]
        row = {"index": i, "side": side, "subject": "", "source": "",
               "reason": "", "summary": str(ln.get("summary") or "")[:40],
               "candidates": cands}
        if i in want and want[i][0]:
            row["subject"], row["source"] = want[i]
        elif side == "debit":
            if sugg:
                row["subject"], row["source"] = sugg[0], "suggestion"
            elif top:
                row["subject"], row["source"] = top, "top_subject"
            else:
                row["reason"] = "本行是借方业务行，但系统没有算出可用的科目建议，需人工补录"
        elif side == "credit":
            s = _summary_subject(ln)
            if s:
                row["subject"], row["source"] = s, "summary_account"
            else:
                row["reason"] = ("本行是贷方资金/往来行，科目取决于钱实际从哪个账户出，"
                                 "系统不代为猜测，请人工指定")
        else:
            try:
                _d0 = float(ln.get("debit") or 0)
                _c0 = float(ln.get("credit") or 0)
            except (TypeError, ValueError):
                _d0 = 0.0
                _c0 = 0.0
            if _d0 == 0 and _c0 == 0:
                # 双 0 行：问题在金额不在科目。填了科目，内核照样报 ZERO_LINE。
                row["blocked"] = "ZERO_LINE"
                row["reason"] = ("本行借贷都是 0，不构成分录：给它填科目也过不了闸门，"
                                 "需要在原单据里删掉这一行、或补上金额")
            elif _d0 < 0 or _c0 < 0:
                row["blocked"] = "NEGATIVE_AMOUNT"
                row["reason"] = ("本行金额为负数，属红字冲销：填科目也过不了闸门，"
                                 "应另开一张红冲凭证（本系统尚未开放该入口）")
            else:
                row["blocked"] = "BOTH_SIDES"
                row["reason"] = ("本行借贷同时有值，一行只能记一个方向："
                                 "填科目也过不了闸门，需要改金额")
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# 【v3.11.3】单边票据的分录补全建议 —— 只给建议，不动账
#
# 真实付款小票（购物小票 / 报销单 / 微信支付凭证）天然只有费用侧：
# 「借 管理费用-差旅费 180」有据可依，「贷 ×× 180」取决于钱从哪个账户出，
# 票面往往看不出来。规则引擎 R001（CAS-BAL-001）判借贷不平衡 → 直接 reject，
# 而系统原先只有 fill-subject（补科目），没有「补一行」的入口 ——
# 单边票据在这里是死胡同：240 题评测集全是预先配平的两行分录，所以
# 测试全绿、真单一上就死。
#
# 三条纪律（缺一条就不许上）：
#   1. 这里只产出**建议**，绝不改 payload —— 改账必须由人发起，走
#      /api/v1/voucher/recheck 重算并重开审批（改分录必须重算结论）。
#   2. 借贷两侧都有金额但不相等时，**不出**「补差额凑平」的建议：
#      那等于替人编一行不存在的业务，是做假账的起点。只能提示人工核对。
#   3. 贷方科目只做**证据转写**（票面文字里写着支付方式才推），
#      推不出就如实说 needs_input，绝不默认塞一个「银行存款」。
# ---------------------------------------------------------------------------
_PAYMENT_EVIDENCE = (
    (("微信", "零钱"), "其他货币资金-微信零钱"),
    (("支付宝", "花呗"), "其他货币资金-支付宝"),
    (("网银", "对公", "银行转", "转账", "银行"), "银行存款"),
    (("现金", "备用金"), "库存现金"),
)


def _payment_evidence(item):
    """从票面可得的全部文字里找支付方式证据。返回 (科目, 命中说明)。"""
    pl = item.get("payload") or {}
    texts = []
    op = pl.get("options") if isinstance(pl.get("options"), dict) else {}
    for k in ("payment_method", "account", "pay_channel"):
        if op.get(k):
            texts.append(("options.%s" % k, str(op[k])))
    if pl.get("summary"):
        texts.append(("summary", str(pl["summary"])))
    if item.get("filename"):
        texts.append(("filename", str(item["filename"])))
    for ln in (pl.get("lines") or []):
        if isinstance(ln, dict) and ln.get("summary"):
            texts.append(("line", str(ln["summary"])))
    for where, txt in texts:
        for kws, subject in _PAYMENT_EVIDENCE:
            hit = [k for k in kws if k in txt]
            if hit:
                return subject, "%s「%s」命中 %s" % (where, txt[:30], "、".join(hit))
    return "", ""


def reconstruct_lines(item):
    """回答：这张单边/不平的票据，缺的那一侧能不能补、补成什么样。

    返回 dict（无建议时返回 None）：
      kind            missing_credit / missing_debit / both_sides_unbalanced
      amount          缺口金额
      proposed_lines  建议补的行（source=reconstructed；须人确认后经 recheck 采纳）
      subject_source  payment_evidence / none
      needs_input     科目推不出时 True，附 candidates
      evidence        支付方式证据的命中说明（给人核对）
      reason          给人看的一句话，按 kind 各说各的
    """
    item = item or {}
    pl = item.get("payload") or {}
    lines = pl.get("lines")
    if not isinstance(lines, list) or not lines:
        lines = pl.get("entries")
    if not isinstance(lines, list) or not lines:
        return None
    debit = credit = 0.0
    sides_known = True
    for ln in lines:
        if not isinstance(ln, dict):
            continue
        try:
            d = float(ln.get("debit") or 0)
            c = float(ln.get("credit") or 0)
        except (TypeError, ValueError):
            sides_known = False
            continue
        debit += d
        credit += c
    debit, credit = round(debit, 2), round(credit, 2)
    if not sides_known or (debit == 0 and credit == 0):
        return None
    if debit > 0 and credit > 0:
        if abs(debit - credit) <= 0.005:
            return None                     # 已平，不需要建议
        return {"kind": "both_sides_unbalanced",
                "amount": round(abs(debit - credit), 2),
                "proposed_lines": [], "subject_source": "none",
                "needs_input": True, "candidates": [], "evidence": "",
                "reason": ("借贷两侧都有金额但不相等（借 %.2f / 贷 %.2f，差 %.2f）。"
                           "系统不会补一行「凑平」——那等于替人编一笔不存在的业务。"
                           "请核对是否有漏记或错记的行。"
                           % (debit, credit, abs(debit - credit)))}
    if debit > 0:
        subject, ev = _payment_evidence(item)
        # 实务陷阱（2026-11-15 R3 实测）：票面金额 3746，明细行只合计 945 ——
        # 明细本身不完整。这时补一行贷方 945 只是把"已知部分"配平，
        # 必须把不一致说出口，不能让人以为补完就万事大吉。
        try:
            _amt = float(pl.get("amount") or 0)
        except (TypeError, ValueError):
            _amt = 0.0
        _mismatch = bool(_amt > 0 and abs(debit - _amt) > 0.005)
        _mismatch_note = ("另注意：票面金额 %.2f 与明细行合计 %.2f 不一致，"
                          "明细可能不完整，缺口可能不止贷方这一行。" % (_amt, debit)
                          if _mismatch else "")
        row = {"summary": "付款（建议补记的贷方资金行）", "subject": subject,
               "debit": 0, "credit": debit, "source": "reconstructed"}
        if subject:
            return {"kind": "missing_credit", "amount": debit,
                    "proposed_lines": [row],
                    "subject_source": "payment_evidence",
                    "needs_input": False, "candidates": [], "evidence": ev,
                    "detail_mismatch": _mismatch,
                    "reason": ("票据只记了费用侧（借方合计 %.2f）。按票面证据（%s）"
                               "建议补贷方「%s」；采纳前请核对钱确实从这个账户出。%s"
                               % (debit, ev, subject, _mismatch_note))}
        return {"kind": "missing_credit", "amount": debit,
                "proposed_lines": [dict(row, subject="")],
                "subject_source": "none", "needs_input": True,
                "candidates": [{"subject": s} for s in _FUND_CANDIDATES],
                "evidence": "", "detail_mismatch": _mismatch,
                "reason": ("票据只记了费用侧（借方合计 %.2f），缺贷方资金行，"
                           "但票面看不出钱从哪个账户出，系统不代为猜测。"
                           "请指定付款账户（银行存款/库存现金/其他货币资金/往来科目）"
                           "后采纳。%s" % (debit, _mismatch_note))}
    return {"kind": "missing_debit", "amount": credit,
            "proposed_lines": [], "subject_source": "none",
            "needs_input": True, "candidates": [], "evidence": "",
            "reason": ("这张单只有贷方（合计 %.2f），缺借方业务行。"
                       "费用科目取决于这笔钱花在什么上，系统不代为猜测，需人工补录。"
                       % credit)}


class ApprovalStore:
    """审批单持久化存储。"""

    def __init__(self):
        self.path = _path()
        self.items = {}
        # 【v3.10.8】审批单是会计档案，比错例库更不能"读不到就当没有"
        self.readonly = False
        self.load_error = None
        self._load()

    def _load(self):
        self.readonly = False
        self.load_error = None
        if not os.path.exists(self.path):
            return                      # 首次运行
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                self.items = json.load(f) or {}
        except Exception as e:
            self.items = {}
            self.readonly = True
            self.load_error = "%s: %s" % (type(e).__name__, e)
            print("[approval] 严重：审批单库读取失败，已进入只读保护（不会覆盖磁盘文件）：%s"
                  % self.load_error, file=sys.stderr)
            traceback.print_exc()

    def save(self):
        if self.readonly:
            print("[approval] 只读保护生效：拒绝用内存里的 %d 张审批单覆盖磁盘文件（原因：%s）"
                  % (len(self.items), self.load_error), file=sys.stderr)
            return False
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.items, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            return True
        except Exception:
            traceback.print_exc()
            return False

    # ---------- 创建 ----------
    def create(self, session_id, voucher, verdict, extra=None):
        """由复核结论创建审批单。"""
        item = {
            "session_id": session_id,
            "created_at": time.time(),
            "amount": float(voucher.get("amount") or 0),
            "summary": voucher.get("summary", ""),
            "subject": voucher.get("subject", ""),
            "scene": voucher.get("scene", ""),
            "verdict": verdict,                     # accept / flag / reject
            "issues": [h.get("msg") for h in (extra or {}).get("issues", [])],
            # 【v3.11.5】存下规则 ID 与严重度：旧写法只留 msg 文本，人工
            # reject/return 时无法回溯是哪条规则 —— 而人工确认正是群体
            # patterns 的唯一合法数据源（见 memory.observe_violation）。
            "rule_ids": sorted({str(h.get("rule_id"))
                                for h in (extra or {}).get("issues", [])
                                if isinstance(h, dict) and h.get("rule_id")}),
            "issue_severity": {str(h.get("rule_id")): (h.get("severity") or "warn")
                               for h in (extra or {}).get("issues", [])
                               if isinstance(h, dict) and h.get("rule_id")},
            "suggestions": (extra or {}).get("suggestions", []),
            "required_stages": self._required_stages(voucher, verdict),
            "current_stage": 0,
            "state": "pending_accountant",
            "history": [{"stage": "accountant", "action": "submitted", "by": "system",
                         "comment": "复核完成，自动提交会计初审", "ts": time.time()}],
            "returned": False,
            "rectify_deadline": None,
            "payload": voucher,
        }
        # 复核直接通过的凭证无需走完整审批链
        if verdict == "accept":
            item["state"] = "auto_approved"
            item["required_stages"] = []
            item["history"].append({"stage": "system", "action": "auto_approved",
                                    "comment": "复核通过，无需人工审批", "ts": time.time()})
        self.items[session_id] = item
        self.save()
        return item

    def _required_stages(self, voucher, verdict):
        """按审批权限表判定需要哪几级。"""
        amount = float(voucher.get("amount") or 0)
        scene = (voucher.get("scene") or "").lower()
        summary = voucher.get("summary") or ""
        subject = voucher.get("subject") or ""
        is_travel = "travel" in scene or any(k in summary for k in ("出差", "差旅", "机票", "高铁", "住宿"))
        is_ent = any(k in summary + subject for k in ("招待", "宴请", "接待", "商务"))

        stages = ["accountant"]
        if is_travel:
            limit = 10000 if any(k in summary for k in ("国际", "国外", "境外")) else 5000
            if amount > limit:
                stages += ["supervisor", "cfo"]
            else:
                stages += ["supervisor"]
        elif is_ent:
            if amount > RIGID_LIMIT:
                # 刚性上限：须办公会审批，财务总监终审
                stages += ["supervisor", "cfo"]
            elif amount > 5000:
                stages += ["supervisor", "cfo"]
            else:
                stages += ["supervisor"]
        else:
            # 非差旅非招待：单笔超 5000 需上级复审，超 10 万需总监终审
            stages += ["supervisor"]
            if amount > 100000:
                stages += ["cfo"]
        if verdict == "reject":
            stages = ["accountant"]
        return stages

    def policy_note(self, voucher):
        """返回本笔适用的审批权限说明（给人看的）。"""
        amount = float(voucher.get("amount") or 0)
        summary = voucher.get("summary", "")
        scene = (voucher.get("scene") or "").lower()
        is_intl = any(k in summary for k in ("国际", "国外", "境外"))
        is_travel = "travel" in scene or any(k in summary for k in ("出差", "差旅", "机票", "高铁", "住宿"))
        is_ent = any(k in summary for k in ("招待", "宴请", "接待", "商务"))
        if is_travel:
            limit = 10000 if is_intl else 5000
            scope = "国际出差" if is_intl else "国内出差"
            return "%s：5000/10000 元以下由部门负责人审批，以上由分管领导审批%s" % (
                scope, "及财务总监" if is_intl else "")
        if is_ent:
            if amount > RIGID_LIMIT:
                return "业务招待费超过 5 万元属刚性上限事项，须经办公会审批；单笔超 5000 元须报分管副总裁审批"
            if amount > 5000:
                return "业务招待费单笔超过 5000 元，须事前报分管副总裁审批"
            return "业务招待费单笔不超过 3000 元、单人不超过 600 元，须附《招待申请单》"
        if amount > 100000:
            return "单笔超过 10 万元，须财务总监终审"
        if amount > 5000:
            return "单笔超过 5000 元，须上级复审"
        return "金额未超过 5000 元，由部门负责人审批即可"

    # ---------- 查询 ----------
    def get(self, session_id):
        return self.items.get(session_id)

    def list(self, stage=None, state=None):
        out = []
        for it in self.items.values():
            if stage and it.get("current_stage") is not None:
                cur = self._cur_stage_key(it)
                if cur != stage:
                    continue
            if state and it.get("state") != state:
                continue
            out.append(it)
        out.sort(key=lambda x: x.get("created_at") or 0, reverse=True)
        return out

    def _cur_stage_key(self, item):
        req = item.get("required_stages") or []
        idx = item.get("current_stage") or 0
        if idx < len(req):
            return req[idx]
        return None

    # ---------------- 审批时效（SLA）----------------
    def sla_view(self, item):
        """把一张单据展开成「每环节用时 / 剩余时间 / 是否超期」。

        取值口径：
          - 已完成环节：用时 = 该环节审批时间 - 进入时间（从 history 取相邻记录）；
          - 当前环节：已耗时 = now - 进入时间，剩余 = SLA - 已耗时；
          - 未开始环节：剩余 = SLA（尚未计时）。
        """
        item = item or {}
        now = time.time()
        stages = list(item.get("required_stages") or [])
        hist = list(item.get("history") or [])
        cur = int(item.get("current_stage") or 0)
        out = []
        # 每个环节的进入时间：history 里第一条该环节记录为准
        entered = {}
        for h in hist:
            k = h.get("stage")
            if k and k not in entered:
                entered[k] = float(h.get("ts") or item.get("created_at") or now)
        prev_ts = float(item.get("created_at") or now)
        for i, k in enumerate(stages):
            limit_h = SLA_HOURS.get(k, 4)
            start = entered.get(k, prev_ts)
            if i < cur:
                # 已完成：取该环节最后一次动作时间作为完成时间
                done_ts = prev_ts
                for h in hist:
                    if h.get("stage") == k:
                        done_ts = float(h.get("ts") or done_ts)
                used = max(0.0, (done_ts - start) / 3600.0)
                out.append({"stage": k, "state": "done", "used_h": round(used, 2),
                            "limit_h": limit_h, "remain_h": 0,
                            "overdue": used > limit_h,
                            "sla": self._stage_limit_text(k, limit_h)})
            elif i == cur:
                used = max(0.0, (now - start) / 3600.0)
                out.append({"stage": k, "state": "doing", "used_h": round(used, 2),
                            "limit_h": limit_h, "remain_h": round(limit_h - used, 2),
                            "overdue": used > limit_h,
                            "sla": self._stage_limit_text(k, limit_h)})
            else:
                out.append({"stage": k, "state": "todo", "used_h": 0,
                            "limit_h": limit_h, "remain_h": limit_h,
                            "overdue": False,
                            "sla": self._stage_limit_text(k, limit_h)})
            prev_ts = start
        return out

    @staticmethod
    def _stage_limit_text(key, limit_h):
        name = {"accountant": "会计初审", "supervisor": "主管复审",
                "cfo": "财务总监终审"}.get(key, key)
        return "%s：%d 小时内完成" % (name, int(limit_h))

    def decorate(self, item):
        """给单据附加 sla 字段（返回副本，不改动原始存储）。"""
        if not item:
            return item
        out = dict(item)
        out["sla"] = self.sla_view(item)
        out["sla_policy"] = SLA_NOTE
        out["sla_hours"] = dict(SLA_HOURS)
        return out

    @staticmethod
    def needs_posting(item):
        """审批已过、但凭证没进账 —— 这笔业务其实没做完。

        判据只认 accepted is False，不认「字段缺失」：老单据没有 ledger
        字段，那是「不知道」而不是「没入账」，不能凭缺失就挂到待办上。
        """
        # state 口径：approved 之外还认 auto_approved —— 复核直接通过、
        # 没走人工审批链的单，账同样没进；只认 approved 会把它们整个
        # 藏起来，账实分叉看不见。
        #
        # ledger 字段缺失按「未入账」处理，这是可证的，不是猜：
        # 入账只有一条通道 —— post_voucher 之后 mark_ledger 无条件回写，
        # 所以「有 ledger 字段」⟺「尝试过入账」；而生产内核长期 vouchers=0，
        # 916 张单没有一张真入过账。旧写法把缺失当「不知道」，结果是一批
        # 未入账单在待办里查无此单 —— 账实分叉被藏起来，比误报更难发现。
        # 唯一算「已入账」的证据是 accepted is True。
        st = (item or {}).get("state")
        if st not in ("approved", "auto_approved"):
            return False
        lg = (item or {}).get("ledger") or {}
        return lg.get("accepted") is not True
        lg = (item or {}).get("ledger") or {}
        return lg.get("accepted") is False

    def mark_ledger(self, session_id, gate):
        """把「这张单到底进账没有」写进审批单本身。

        入账结果若只活在那一次 HTTP 响应的 ledger_gate 里，刷新页面后
        「审批通过但凭证没入账」的单与正常单长得一模一样；月底对账才发现
        少了凭证，那时已无从知道断在哪一步。
        """
        item = self.items.get(session_id)
        if not item:
            return False
        g = gate or {}
        item["ledger"] = {
            "accepted": bool(g.get("accepted")),
            "code": g.get("code") or "",
            "voucher_no": g.get("voucher_no") or "",
            "mode": g.get("mode") or "",
            "kernel_down": bool(g.get("kernel_down")),
            "message": str(g.get("message") or "")[:300],
            "checked_at": time.time(),
        }
        if not self.save():
            # 内存里标了、盘上没有：重启即丢，必须出声
            print("[approval] 严重：入账结果未能写入审批单 session=%s" % session_id,
                  file=sys.stderr)
            return False
        return True

    def todo(self, stage=None, include_unposted=False):
        """待办列表：按当前审批人筛选。

        include_unposted：把「审批通过、但凭证没进账」的单也列出来。
        默认关，是因为它语义上属于账务未结事项而非审批待办；必须能开，
        是因为这类单 state 已是 approved，会被下面那个 continue 整个剔除 ——
        界面上它就和已入账的正常单没区别了，账实分叉被藏起来。
        """
        out = []
        for it in self.items.values():
            if include_unposted and self.needs_posting(it):
                out.append(it)
                continue
            if it.get("state") in ("approved", "rejected_by_accountant",
                                   "rejected_by_supervisor", "rejected_by_cfo",
                                   "auto_approved"):
                continue
            cur = self._cur_stage_key(it)
            if stage and cur != stage:
                continue
            out.append(it)
        out.sort(key=lambda x: x.get("created_at") or 0)
        return out

    # ---------- 流转 ----------
    def act(self, session_id, approver, decision, comment=""):
        """审批动作：approve / reject / return（退回补正）。"""
        item = self.items.get(session_id)
        if not item:
            return {"ok": False, "error": "审批单不存在"}
        cur = self._cur_stage_key(item)
        if cur is None:
            return {"ok": False, "error": "该凭证已审批完毕", "state": item.get("state")}
        if approver != cur:
            return {"ok": False, "error": "当前应由「%s」处理" % self._stage_name(cur),
                    "current_stage": cur}
        stage_name = self._stage_name(cur)

        if decision == "reject":
            item["state"] = "rejected_by_" + cur
            item["history"].append({"stage": cur, "action": "reject", "by": approver,
                                    "comment": comment, "ts": time.time()})
            self.save()
            return {"ok": True, "state": item["state"], "history": item["history"],
                    "message": "已退回，流程终止"}

        if decision == "return":
            # 退回补正：票据不合规，需在 3 个工作日内补充材料
            item["returned"] = True
            item["rectify_deadline"] = time.time() + RECTIFY_DAYS * 86400
            item["state"] = "returned_" + cur
            item["history"].append({"stage": cur, "action": "return", "by": approver,
                                    "comment": comment, "ts": time.time()})
            self.save()
            return {"ok": True, "state": item["state"], "history": item["history"],
                    "message": "已出具《整改通知书》，需在 %d 个工作日内补充材料" % RECTIFY_DAYS}

        # 通过
        item["history"].append({"stage": cur, "action": "approve", "by": approver,
                                "comment": comment, "ts": time.time()})
        req = item.get("required_stages") or []
        idx = (item.get("current_stage") or 0) + 1
        item["current_stage"] = idx
        if idx < len(req):
            nxt = req[idx]
            item["state"] = "pending_" + nxt
            msg = "已通过%s，流转至「%s」" % (stage_name, self._stage_name(nxt))
        else:
            item["state"] = "approved"
            item["payment_deadline"] = time.time() + PAYMENT_DAYS * 86400
            msg = "审批完成，财务将在 %d 个工作日内付款" % PAYMENT_DAYS
        self.save()
        return {"ok": True, "state": item["state"], "history": item["history"],
                "message": msg}

    def fill_subject(self, session_id, by, assigns=None, mode="suggestion"):
        """把会计科目填进分录。只填空的，绝不覆盖已有科目。

        四条纪律（每条都对应一类真实事故）：
        1) 已有科目一个字都不动 —— 人写的字不得被改回。
        2) 每行标注来源（suggestion / top_subject / summary_account / manual），
           否则事后分不清「系统猜的」还是「会计定的」。
        3) 已审批完成的单据拒绝修改 —— 记账后不可改。
        4) 方向不能错：费用科目只站借方；贷方只接受人工指定，或摘要里本来
           就写着的科目名。拿费用科目顶贷方，借贷照样平，内核查不出来。
        """
        item = self.items.get(session_id)
        if not item:
            return {"ok": False, "code": "UNKNOWN_SESSION", "error": "审批单不存在"}
        st = str(item.get("state") or "")
        if not (st.startswith("pending_") or st.startswith("returned_")):
            return {"ok": False, "code": "STATE_LOCKED",
                    "error": "该单据当前状态为「%s」，不可再改分录；"
                             "只有审批中的单据可以补科目" % st}
        pl = item.get("payload") or {}
        lines = pl.get("lines")
        if not isinstance(lines, list) or not lines:
            lines = pl.get("entries")
        if not isinstance(lines, list) or not lines:
            return {"ok": False, "code": "EMPTY_LINES", "error": "该单据没有分录明细"}

        rows = resolve_line_subjects(item, assigns=assigns)
        filled, needs, skipped = [], [], []
        for r in rows:
            if r.get("subject"):
                lines[r["index"]]["subject"] = r["subject"]
                lines[r["index"]]["subject_source"] = r["source"]
                filled.append({"index": r["index"], "subject": r["subject"],
                               "source": r["source"], "side": r["side"]})
            elif r.get("blocked"):
                # 这类行的毛病不在科目上，进 needs_input 等于让人白填
                skipped.append({"index": r["index"], "code": r["blocked"],
                                "reason": r["reason"], "summary": r["summary"]})
            else:
                needs.append({"index": r["index"], "side": r["side"],
                              "reason": r["reason"], "summary": r["summary"],
                              "candidates": r["candidates"]})

        if not filled and not needs and skipped:
            # 只有「科目之外」的问题时，不许说成「需人工补科目」——
            # 那会让人去填一个填了也没用的字段。
            return {"ok": False, "code": "LINES_UNUSABLE",
                    "error": ("这些行的问题不在科目上，填科目也过不了闸门："
                              + "；".join(s["reason"] for s in skipped[:3])),
                    "blocked_lines": skipped}
        if not filled and not needs:
            return {"ok": False, "code": "NOTHING_TO_FILL",
                    "error": "没有可填的分录（科目都已填好）"}
        if not filled and needs:
            # 全都无从判定时不假装成功：系统不知道钱从哪个账户出，
            # 这是信息缺口，不是可以靠猜补上的东西。
            return {"ok": False, "code": "NEEDS_INPUT",
                    "error": "分录科目都需人工指定：系统不代为猜测资金/往来科目",
                    "needs_input": needs}

        # 两处存同一件事就必须同步改，否则「一屏两套数」
        if isinstance(pl.get("lines"), list):
            pl["lines"] = lines
        if isinstance(pl.get("entries"), list):
            pl["entries"] = lines
        if not str(pl.get("subject") or "").strip():
            # 凭证级科目取借方业务行，不能取「银行存款」——那是对方科目
            biz = [f for f in filled if f["side"] == "debit"] or filled
            pl["subject"] = biz[0]["subject"]
        item["payload"] = pl
        item["subject_filled_at"] = time.time()
        item["subject_filled_by"] = by
        item.setdefault("history", []).append({
            "stage": st, "action": "fill_subject", "by": by,
            "comment": "补填分录科目 %d 行（来源：%s）"
                       % (len(filled), ",".join(sorted({f["source"] for f in filled}))),
            "ts": time.time()})
        if not self.save():
            # 落盘失败必须把内存回滚到磁盘状态，否则内存与磁盘分叉
            self._load()
            return {"ok": False, "code": "SAVE_FAILED",
                    "error": "分录已改但落盘失败，已回滚到磁盘状态，请重试"}
        return {"ok": True, "filled": filled, "needs_input": needs, "skipped": skipped,
                "complete": not needs,
                "state": item.get("state"),
                "message": ("已补填 %d 行科目，可重试终审" % len(filled)) if not needs
                           else ("已补填 %d 行科目；另有 %d 行贷方资金/往来行需人工指定"
                                 "后才能入账" % (len(filled), len(needs)))}

    def _stage_name(self, key):
        for s in STAGES:
            if s["key"] == key:
                return s["name"]
        return key

    def overdue(self):
        """超时审批单（华为机制：超时视同同意）。"""
        out = []
        now = time.time()
        for it in self.items.values():
            if it.get("state", "").startswith("pending_"):
                cur = self._cur_stage_key(it)
                last = it.get("history") or []
                since = last[-1]["ts"] if last else it.get("created_at", now)
                waited = now - since
                if waited > APPROVAL_TIMEOUT:
                    out.append({"session_id": it.get("session_id"), "stage": cur,
                                "waited_days": round(waited / 86400, 1),
                                "amount": it.get("amount"), "summary": it.get("summary"),
                                "note": "审批超时，按制度默认视同同意，责任仍由该审批人承担"})
        return out

    def stats(self):
        """看板统计：各环节在办量与通过率。"""
        by_stage = {s["key"]: {"name": s["name"], "pending": 0, "approved": 0, "rejected": 0}
                    for s in STAGES}
        auto = 0
        for it in self.items.values():
            for h in it.get("history") or []:
                st = by_stage.get(h.get("stage"))
                if not st:
                    continue
                if h.get("action") == "approve":
                    st["approved"] += 1
                elif h.get("action") == "reject":
                    st["rejected"] += 1
            cur = self._cur_stage_key(it)
            if cur and it.get("state", "").startswith("pending_"):
                by_stage[cur]["pending"] += 1
            if it.get("state") == "auto_approved":
                auto += 1
        return {"by_stage": by_stage, "auto_approved": auto,
                "total": len(self.items),
                "returned": sum(1 for it in self.items.values() if it.get("returned")),
                "payment_days": PAYMENT_DAYS, "rectify_days": RECTIFY_DAYS,
                "approval_timeout_days": APPROVAL_TIMEOUT // 86400}


# 全局单例
STORE = ApprovalStore()


def stage_info():
    """三级节点说明（前端展示用）。"""
    return {"stages": STAGES, "policy_matrix": APPROVAL_MATRIX,
            "rigid_limit": RIGID_LIMIT, "payment_days": PAYMENT_DAYS,
            "rectify_days": RECTIFY_DAYS,
            "note": "审批权限按华为费用制度口径：国内差旅 5000 元、国际差旅 10000 元、"
                    "招待费 5000 元为分级界限，超过 5 万元属刚性上限事项须办公会审批"}
