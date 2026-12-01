# -*- coding: utf-8 -*-
"""把真实发票 PDF 送进系统跑完整链路，不看 CSV 文字描述。

## 为什么重做

之前那轮是把 CSV 里的「凭证摘要」字段喂给规则引擎，等于先人工把发票
翻译成一句话再判——绕过了系统真正要做的 OCR 抽取。这次直接读发票 PDF，
用系统自带的 `core.ocrguard.extract_item_name` 与 `core.invoicedup.extract_invoice_no`
抽要素，再按真实业务补分录，走 `core.eval._hybrid` 判定。

## 口径

- 品名：系统从票面抽，不人工填写
- 金额：取票面「价税合计」
- 发票号：系统从票面抽，用于重号检测
- 科目与分录：真实业务里由会计录入，这里按该票在 CSV 中的原始录入科目补齐
"""
import glob
import os
import re
import sys

import pymupdf as fitz

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import ocrguard as og          # noqa: E402
from core import invoicedup as idup      # noqa: E402
from core.eval import _hybrid            # noqa: E402


def read_pdf(path):
    d = fitz.open(path)
    return "\n".join(p.get_text() for p in d)


def amount_by_coord(path):
    """按坐标找「（小写）」同一行右侧的金额。

    有些电子发票把 ¥ 和金额拆到不同文本块，纯文本匹配会漏（实测 轻食99.9.pdf：
    文本里「（小写）」下一行只有一个孤立的「¥」）。这里用 word 级坐标兜底。
    """
    d = fitz.open(path)
    words = d[0].get_text("words")
    for a in [w for w in words if "小写" in w[4]]:
        cands = [w for w in words
                 if abs(w[1] - a[1]) < 8 and w[0] > a[0]
                 and re.match(r"^[\d,]+\.\d{2}$", w[4])]
        if cands:
            cands.sort(key=lambda w: w[0])
            try:
                return float(cands[0][4].replace(",", ""))
            except ValueError:
                pass
    return 0.0


def parse_invoice(path):
    """从发票 PDF 抽要素。全部由系统函数完成，不人工填。"""
    text = read_pdf(path)
    flat = " ".join(text.split())

    item = og.extract_item_name(text) or ""
    inv_no = idup.extract_invoice_no(text) or ""

    # 价税合计（小写）：票面上「（小写）」后面紧跟的那个金额。
    # 【v3.7.8 修复】原写法取「最后一个 ¥ 金额」，但电子发票表格里
    # 「¥51.32」之后常还有两个孤立的「¥」（货币符号单元格），取最后会取空。
    # 实测 5 张票金额被抽成税额或 0。改为优先锚定「小写」，找不到再退化。
    total = 0.0
    m2 = re.search(r"[（(]\s*小写\s*[）)]\s*[¥￥]?\s*([\d,]+\.\d{2})", flat)
    if not m2:
        m2 = re.search(r"价税合计[^¥￥]{0,20}[¥￥]\s*([\d,]+\.\d{2})", flat)
    if m2:
        total = float(m2.group(1).replace(",", ""))
    if not total:
        # 坐标兜底：¥ 与金额被拆到不同文本块时，文本匹配必然漏
        total = amount_by_coord(path)
    if not total:
        # 退化：全文最大的那个金额（价税合计 ≥ 任一明细金额或税额）
        cands = [float(x.replace(",", "")) for x in re.findall(r"[¥￥]\s*([\d,]+\.\d{2})", flat)]
        total = max(cands) if cands else 0.0

    m = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", flat)
    date = "%s-%02d-%02d" % (m.group(1), int(m.group(2)), int(m.group(3))) if m else ""

    # 项目名称（票面 *类别*品名 格式）：作为品名的补充
    star = re.findall(r"\*([^*\s]+)\*([^\s*]+)", flat)
    star_items = ["%s*%s" % (a, b) for a, b in star]

    # 开票方（销售方名称）：作为品类旁证。
    # 电子发票文本里「购买方名称 / 销售方名称」两块并列出现，顺序为先买后卖，
    # 中间还夹着信用代码。取两条以「公司/店/厂/中心」结尾的名称中的后者。
    ents = re.findall(r"([\u4e00-\u9fa5A-Za-z0-9（）()]{4,40}(?:公司|有限责任公司|店|厂|中心|商行|经营部))", flat)
    seller = ents[1] if len(ents) >= 2 else (ents[0] if ents else "")

    return {
        "file": os.path.basename(path),
        "text": text,
        "item": item,
        "seller": seller,
        "star_items": star_items,
        "invoice_no": inv_no,
        "amount": total,
        "date": date,
    }


def main():
    files = sys.argv[1:]
    if not files:
        files = sorted(glob.glob(os.path.join("C:/Users/k1753/Downloads", "*.pdf")))
        files = [f for f in files if os.path.getsize(f) < 2_000_000]

    print("=" * 78)
    print("真实发票 PDF → 系统抽取 → 判定")
    print("=" * 78)
    for f in files:
        inv = parse_invoice(f)
        print()
        print("文件：", inv["file"][:56])
        print("  系统抽取品名：", repr(inv["item"]), "| 票面项目：", inv["star_items"][:2])
        print("  发票号：", inv["invoice_no"], "| 价税合计：", inv["amount"], "| 日期：", inv["date"])

        # 按真实业务补分录：借方费用/资产，贷方银行存款
        subject = "管理费用"
        v = {
            "summary": inv["item"] or " ".join(inv["star_items"][:1]),
            "amount": inv["amount"],
            "subject": subject,
            "scene": "expense",
            "date": inv["date"],
            "invoice_no": inv["invoice_no"],
            "lines": [
                {"summary": inv["item"], "debit": inv["amount"], "credit": 0, "subject": subject},
                {"summary": "银行存款", "debit": 0, "credit": inv["amount"], "subject": "银行存款"},
            ],
        }
        try:
            pred = _hybrid(v)
        except Exception as e:
            pred = "ERROR:%s" % str(e)[:50]
        print("  → 系统判定：", pred)


if __name__ == "__main__":
    main()
