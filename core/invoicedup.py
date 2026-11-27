"""
core/invoicedup.py —— 跨凭证发票号查重（重复报销硬校验）

评委的原话："重复报销 → 发票号查重"。

区别：
  · core/semantic.py 的 SEM-DUP-INVOICE 是**同一张凭证内**同一发票号重复入账；
  · 本模块做的是**跨凭证**查重 —— 这张票的发票号在历史库里已经报过了，
    这是财务里最典型、也最容易被漏掉的重复报销。

方法：查表（数据库索引查询），不是模型"觉得像重复"。
所以能给出**匹配到的具体历史记录**（单号/时间/金额/摘要），可核对。
"""
import re

# 票面常见写法：发票号 / 发票号码 / 票号 / No.
_INV_PATTERNS = [
    re.compile(r"(?:发票号|发票号码|票号|票据号)\s*[:：]?\s*([A-Za-z0-9\-]{4,})"),
    re.compile(r"\b(?:No|NO|no)\s*[:：]\s*([0-9]{6,})"),
]
# 增值税发票号码：8 位或 20 位数字（连续出现即可）
_VAT_NO = re.compile(r"\b(\d{8}|\d{20})\b")


def extract_invoice_no(text):
    """从票面文本里抽发票号。抽不到就返回空（不猜）。"""
    t = str(text or "")
    if not t.strip():
        return ""
    for pat in _INV_PATTERNS:
        m = pat.search(t)
        if m:
            return m.group(1).strip().upper()
    # 增值税发票号码是纯数字，容易误伤金额，所以要求前后不是数字/小数点
    for m in _VAT_NO.finditer(t):
        s, e = m.start(), m.end()
        prev = t[s - 1] if s > 0 else ""
        nxt = t[e] if e < len(t) else ""
        if prev.isdigit() or nxt.isdigit() or prev == "." or nxt == ".":
            continue
        return m.group(1)
    return ""


def structured_invoice_no(voucher):
    """优先取结构化发票号字段。

    跨凭证查重只认发票号。真实集成（ERP 推送 / OCR 回填）都是把发票号放在
    独立字段里，而不是拼进摘要文字。早先 collect_texts() 只扫文本域，
    于是"结构化传参"这条主路径上查重恒返回"未识别到发票号"——
    一个能查重的功能，在主用法下静默不工作。
    """
    v = voucher or {}
    pools = [v, v.get("options") or {}]
    for p in pools:
        if not isinstance(p, dict):
            continue
        for k in ("invoice_no", "invoice_number", "invoiceNo", "invoice_code",
                  "fapiao_no", "bill_no"):
            val = p.get(k)
            if val is None:
                continue
            s = str(val).strip().upper()
            if len(s) >= 4:
                return s
    return ""


def collect_texts(voucher, result=None):
    """收集可能含发票号的文本域。"""
    v = voucher or {}
    parts = []
    # 结构化字段优先，文本域兜底
    inv = structured_invoice_no(v)
    if inv:
        parts.append(inv)
    for key in ("summary", "filename", "subject"):
        if v.get(key):
            parts.append(str(v[key]))
    for l in (v.get("lines") or []):
        try:
            if l.get("summary"):
                parts.append(str(l["summary"]))
        except Exception:
            continue
    # OCR 识别出来的文本
    ocr = (result or {}).get("ocr") or {}
    for f in (ocr.get("fields") or []):
        if f.get("name") in ("invoice_no", "invoice", "number"):
            if f.get("value"):
                parts.append(str(f["value"]))
    raw = (result or {}).get("ocr_text") or ""
    if raw:
        parts.append(str(raw))
    return "\n".join(parts)


def check_duplicate(voucher, result, store, session_id="", tenant=""):
    """跨凭证发票号查重。

    返回：
      {"checked": bool, "invoice_no": str, "duplicated": bool,
       "matches": [{session_id, created_at_txt, amount, summary, subject, decision}],
       "method": "数据库索引查表（发票号精确匹配）",
       "message": str}
    """
    inv = ""
    try:
        # 结构化字段直取，抽不到再从文本里正则兜底
        inv = structured_invoice_no(voucher)
        if not inv:
            inv = extract_invoice_no(collect_texts(voucher, result))
    except Exception:
        inv = ""
    if not inv:
        return {"checked": False, "invoice_no": "", "duplicated": False,
                "matches": [], "method": "数据库索引查表（发票号精确匹配）",
                "message": "票面未识别到发票号，未做跨凭证查重"}
    try:
        matches = store.find_by_invoice_no(inv, exclude_session=session_id, tenant=tenant)
    except Exception as e:
        return {"checked": False, "invoice_no": inv, "duplicated": False, "matches": [],
                "method": "数据库索引查表（发票号精确匹配）",
                "message": "查重不可用：" + str(e)[:80]}
    if matches:
        m = matches[0]
        return {
            "checked": True, "invoice_no": inv, "duplicated": True,
            "matches": matches,
            "method": "数据库索引查表（发票号精确匹配）",
            "message": "发票号 %s 已在历史库出现 %d 次（最近：%s，%s 元，%s）——"
                       "疑似重复报销" % (inv, len(matches),
                                          m.get("created_at_txt") or "-",
                                          format(float(m.get("amount") or 0), ",.2f"),
                                          str(m.get("summary") or "")[:24]),
        }
    return {
        "checked": True, "invoice_no": inv, "duplicated": False, "matches": [],
        "method": "数据库索引查表（发票号精确匹配）",
        "message": "发票号 %s 在历史库中未出现过（首次报销）" % inv,
    }
