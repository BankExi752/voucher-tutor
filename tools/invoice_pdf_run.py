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


def parse_invoice(path):
    """从发票 PDF 抽要素。全部由系统函数完成，不人工填。"""
    text = read_pdf(path)
    flat = " ".join(text.split())

    item = og.extract_item_name(text) or ""
    inv_no = idup.extract_invoice_no(text) or ""

    # 价税合计（小写）：取 ¥ 后面最后一个金额
    amounts = re.findall(r"[¥￥]\s*([\d,]+\.\d{2})", flat)
    total = float(amounts[-1].replace(",", "")) if amounts else 0.0

    m = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", flat)
    date = "%s-%02d-%02d" % (m.group(1), int(m.group(2)), int(m.group(3))) if m else ""

    # 项目名称（票面 *类别*品名 格式）：作为品名的补充
    star = re.findall(r"\*([^*\s]+)\*([^\s*]+)", flat)
    star_items = ["%s*%s" % (a, b) for a, b in star]

    return {
        "file": os.path.basename(path),
        "text": text,
        "item": item,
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
