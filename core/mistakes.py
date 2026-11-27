"""
core/mistakes.py —— 错例知识库（会计版）

借鉴"全等结构化探究工坊"的错例库设计三原则，落到财务凭证场景：

1. **去重按"错法"而非"次数"**
   指纹 = 凭证指纹 + 规范化后的错因码集合。
   同一类错法重复提交只累加 hits，统计出的"有几种错法"不会被反复提交刷高。
   （会计场景：同一类问题反复出现 → 说明规则/流程需要改，不是刷分）

2. **保留原文**
   每条错例保留：原始摘要、命中规则的 msg / basis / human_effect / fix_hint。
   只留计数的话，知识库检索不出任何具体内容——这是 RAG 语料的唯一来源。

3. **纯函数 + 注入时间**
   不绑定运行时 API，浏览器 / 服务端 / 教师后台可共用同一份实现。

错误分类（会计口径，6 类）：
  condition_missing  要件缺失 —— 报销材料/审批要件不齐
  standard_exceeded 超标未达 —— 超出费用标准
  approval_missing  审批缺失 —— 未经对应层级审批
  accounting_error  会计处理错 —— 科目用错、借贷不平、符号错
  timing_issue      时效问题 —— 超期报销、超期付款
  compliance_risk   合规风险 —— 发票丢失、重复报销、礼品款待、私费公报
"""
import json
import os
import sys
import time
import traceback

import config

# 错误分类定义（顺序即展示优先级）
ERROR_ORDER = [
    "accounting_error",
    "condition_missing",
    "approval_missing",
    "standard_exceeded",
    "timing_issue",
    "compliance_risk",
]

ERROR_LABELS = {
    "accounting_error": "会计处理错误",
    "condition_missing": "要件缺失",
    "approval_missing": "审批缺失",
    "standard_exceeded": "超标未达",
    "timing_issue": "时效问题",
    "compliance_risk": "合规风险",
}

# 各规则的错误分类映射：rule_id -> error_type
# 未列出的规则按 severity 与 clause 关键词兜底推断
RULE_ERROR_TYPE = {
    # 会计处理
    "R001": "accounting_error",   # 借贷平衡
    "R004": "accounting_error",   # 科目缺失
    "R005": "accounting_error",   # 金额符号
    "R008": "accounting_error",   # 零金额
    "R009": "accounting_error",   # 空凭证
    "R017": "accounting_error",   # 小数精度
    "R018": "accounting_error",   # 交通费科目归集
    "R019": "accounting_error",   # 其他应收款
    "R004X": "accounting_error",
    # 审批缺失
    "R002": "approval_missing",
    "R003": "approval_missing",
    "R071": "approval_missing",
    "R151": "approval_missing",
    # 超标
    "R006": "standard_exceeded",
    "R007": "standard_exceeded",
    "R010": "standard_exceeded",
    "R040": "standard_exceeded",
    "R041": "standard_exceeded",
    "R042": "standard_exceeded",
    "R043": "standard_exceeded",
    "R045": "standard_exceeded",
    "R046": "standard_exceeded",
    "R076": "standard_exceeded",
    # 要件缺失
    "R020": "condition_missing",
    "R021": "condition_missing",
    "R022": "condition_missing",
    "R023": "condition_missing",
    "R074": "condition_missing",
    "R112": "condition_missing",
    "R113": "condition_missing",
    # 时效
    "R090": "timing_issue",
    "R091": "timing_issue",
    "R130": "timing_issue",
    "R131": "timing_issue",
    # 合规
    "R030": "compliance_risk",
    "R031": "compliance_risk",
    "R032": "compliance_risk",
    "R070": "compliance_risk",
    "R092": "compliance_risk",
    "R093": "compliance_risk",
    "R094": "compliance_risk",
    "R095": "compliance_risk",
}

MAX_CASES = 400


def _path():
    return config.DATA_DIR + "/mistakes.json"


def _fingerprint(text):
    """FNV-1a 32 位：够短够散，不引入 crypto 依赖，前后端同值。"""
    h = 0x811C9DC5
    for ch in str(text or ""):
        h ^= ord(ch)
        h = (h * 0x01000193) & 0xFFFFFFFF
    return format(h, "08x")


def normalize_text(text):
    """全角转半角 + 压缩空白 + 统一大写：让「AB = DE」与「ab=de」算同一份。"""
    s = str(text or "")
    out = []
    for ch in s:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        elif code == 0x3000:
            out.append(" ")
        else:
            out.append(ch)
    return " ".join("".join(out).split()).upper()


def classify_hit(hit):
    """把一条规则命中映射到错误分类。"""
    rid = hit.get("rule_id") or ""
    if rid in RULE_ERROR_TYPE:
        return RULE_ERROR_TYPE[rid]
    sev = hit.get("severity", "warn")
    msg = (hit.get("msg") or "") + (hit.get("clause") or "")
    if any(k in msg for k in ("审批", "授权", "层级")):
        return "approval_missing"
    if any(k in msg for k in ("超标", "超标准", "超限", "超额", "限额")):
        return "standard_exceeded"
    if any(k in msg for k in ("时限", "超期", "逾期", "补正", "时限")):
        return "timing_issue"
    if any(k in msg for k in ("发票", "丢失", "重复", "礼", "宴请", "合规", "红线", "私费")):
        return "compliance_risk"
    if any(k in msg for k in ("材料", "要件", "附件", "申请单", "行程单", "水单", "要件")):
        return "condition_missing"
    if sev == "block":
        return "accounting_error"
    return "condition_missing"


def voucher_fingerprint(voucher):
    """凭证指纹：金额 + 归一化摘要 + 科目。"""
    return _fingerprint("|".join([
        str(voucher.get("amount") or 0),
        normalize_text(voucher.get("summary", "")),
        normalize_text(voucher.get("subject", "")),
    ]))


def build_cases(voucher, rule_hits, session_id="", tenant_id="", at=None):
    """由一次复核结果构造错例条目列表。

    每条命中规则生成一条错例；同一规则在一次复核中只出现一次。
    """
    ts = at or time.time()
    vf = voucher_fingerprint(voucher)
    cases = []
    seen = set()
    for h in (rule_hits or []):
        rid = h.get("rule_id") or ""
        if rid in seen:
            continue
        seen.add(rid)
        etype = classify_hit(h)
        code = "%s:%s" % (h.get("clause_id") or rid, etype)
        cases.append({
            "id": "m_" + _fingerprint("|".join([vf, code])),
            "at": ts,
            "lastAt": ts,
            "session_id": session_id,
            "tenant_id": tenant_id,
            "voucher_fp": vf,
            "amount": voucher.get("amount") or 0,
            "summary": str(voucher.get("summary") or "")[:200],
            "subject": voucher.get("subject") or "",
            "scene": voucher.get("scene") or "",
            "rule_id": rid,
            "clause_id": h.get("clause_id") or "",
            "clause": h.get("clause") or "",
            "severity": h.get("severity") or "warn",
            "errorType": etype,
            "code": code,
            # 保留原文：批改语料与 RAG 语料的来源
            "msg": h.get("msg") or "",
            "basis": h.get("basis") or "",
            "human_effect": h.get("human_effect") or "",
            "fix_hint": h.get("fix_hint") or "",
            "title": "%s（%s）" % (h.get("msg") or h.get("clause") or rid,
                                  h.get("clause_id") or rid),
            "hits": 1,
            "source": "system",
        })
    return cases


class MistakeStore:
    """错例库持久化。"""

    def __init__(self):
        self.path = _path()
        self.cases = []
        # 【v3.10.8】readonly / load_error 不是装饰：
        # 「磁盘上的库读不出来」与「库里本来就没有错例」是两件事。
        # 以前两者混为一谈（except 里置空），紧接着 save() 用空表覆盖原文件 ——
        # 一次权限或 IO 抖动就能把整个错例库静默清零（2026-11-13 00:39 已真实发生）。
        self.readonly = False
        self.load_error = None
        self._load()

    def _load(self):
        self.readonly = False
        self.load_error = None
        if not os.path.exists(self.path):
            return                      # 首次运行：确实没有数据，不是读失败
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.cases = data.get("cases") if isinstance(data, dict) else (data or [])
        except Exception as e:
            self.cases = []
            self.readonly = True        # 进只读：宁可这次不记，也不许覆盖磁盘
            self.load_error = "%s: %s" % (type(e).__name__, e)
            print("[mistakes] 严重：错例库读取失败，已进入只读保护（不会覆盖磁盘文件）：%s"
                  % self.load_error, file=sys.stderr)
            traceback.print_exc()

    def save(self):
        if self.readonly:
            print("[mistakes] 只读保护生效：拒绝用内存里的 %d 条覆盖磁盘文件（原因：%s）"
                  % (len(self.cases), self.load_error), file=sys.stderr)
            return False
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"schema_version": "1.0", "cases": self.cases},
                          f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            return True
        except Exception:
            # 写失败也必须出声：静默失败的存储等于没有存储
            traceback.print_exc()
            return False

    def record(self, voucher, rule_hits, session_id="", tenant_id=""):
        """记入错例。相同指纹只累加 hits 与 lastAt，不新增条目。"""
        incoming = build_cases(voucher, rule_hits, session_id, tenant_id)
        added, merged = [], []
        for c in incoming:
            idx = next((i for i, x in enumerate(self.cases) if x["id"] == c["id"]), -1)
            if idx >= 0:
                old = self.cases[idx]
                old["hits"] = int(old.get("hits", 1)) + 1
                old["lastAt"] = c["at"]
                merged.append(old)
            else:
                self.cases.insert(0, c)
                added.append(c)
        if len(self.cases) > MAX_CASES:
            self.cases.sort(key=lambda x: x.get("lastAt", 0), reverse=True)
            del self.cases[MAX_CASES:]
        if added or merged:
            self.save()
        return {"added": added, "merged": merged,
                "count": len(self.cases),
                "new_count": len(added),
                # persisted=False 表示「记了但没落盘」——调用方据此不能宣称已入库
                "persisted": not self.readonly,
                "store_error": self.load_error}

    def list(self, error_type=None, rule_id=None, keyword=None, limit=None):
        out = self.cases
        if error_type and error_type != "all":
            out = [c for c in out if c.get("errorType") == error_type]
        if rule_id:
            out = [c for c in out if c.get("rule_id") == rule_id]
        if keyword:
            kw = normalize_text(keyword)
            out = [c for c in out
                   if kw in normalize_text(c.get("summary", "") + c.get("msg", ""))]
        out = sorted(out, key=lambda x: x.get("lastAt", 0), reverse=True)
        return out[:limit] if limit else out

    def stats(self):
        """按错因统计：错法种类数 + 出现总次数（分开报，不混为一谈）。"""
        by_type = {t: {"label": ERROR_LABELS[t], "kinds": 0, "hits": 0}
                   for t in ERROR_ORDER}
        by_rule = {}
        for c in self.cases:
            t = c.get("errorType", "condition_missing")
            if t in by_type:
                by_type[t]["kinds"] += 1
                by_type[t]["hits"] += int(c.get("hits", 1))
            rid = c.get("rule_id", "")
            if rid:
                r = by_rule.setdefault(rid, {"rule_id": rid, "clause_id": c.get("clause_id", ""),
                                            "clause": c.get("clause", ""), "kinds": 0, "hits": 0})
                r["kinds"] += 1
                r["hits"] += int(c.get("hits", 1))
        return {
            "total_cases": len(self.cases),
            "total_hits": sum(int(c.get("hits", 1)) for c in self.cases),
            "by_type": by_type,
            "by_rule": sorted(by_rule.values(), key=lambda x: x["hits"], reverse=True)[:20],
            "error_types": [{"key": t, "label": ERROR_LABELS[t]} for t in ERROR_ORDER],
            "note": "「错法种类」按指纹去重统计，「出现次数」是累计提交量；"
                    "两者分开报，避免反复提交把分布刷高",
        }

    def export_rag(self, limit=200):
        """导出为可直接喂知识库的 RAG 文档（Markdown 文本块）。"""
        docs = []
        for c in self.cases[:limit]:
            t = ERROR_LABELS.get(c.get("errorType", ""), c.get("errorType", ""))
            body = []
            if c.get("summary"):
                body.append("实际发生的凭证摘要：「%s」，金额 %s 元，原填科目 %s。" % (
                    c["summary"], c.get("amount", 0), c.get("subject") or "未填"))
            if c.get("msg"):
                body.append("系统判定问题：%s（准则 %s）。" % (
                    c["msg"], c.get("clause_id") or c.get("rule_id") or ""))
            if c.get("basis"):
                body.append("依据：%s" % c["basis"])
            if c.get("human_effect"):
                body.append("不改的后果：%s" % c["human_effect"])
            if c.get("fix_hint"):
                body.append("整改建议：%s" % c["fix_hint"])
            body.append("本类错误累计出现 %d 次。" % int(c.get("hits", 1)))
            docs.append({
                "id": c["id"],
                "title": "【%s】%s" % (t, c.get("title") or c.get("msg", "")),
                "category": "错例库",
                "content": "".join(body),
                "keywords": [t, c.get("clause", "") or "", c.get("rule_id", "") or ""],
                "source": "VoucherTutor 错例库（真实复核产出）",
                "error_type": c.get("errorType"),
                "hits": int(c.get("hits", 1)),
            })
        return docs


STORE = MistakeStore()
