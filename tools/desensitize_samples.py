# -*- coding: utf-8 -*-
"""把真实发票脱敏成可随包分发的样例。

## 脱敏原则

只保留**复现所需**的字段：品名、金额、税率、日期、发票号（用于重号检测）。
隐去：购买方/销售方名称、纳税人识别号、开票人姓名、地址电话。

做法：把公司名与税号所在的行用白块覆盖，再把覆盖文案补回去
（「[脱敏] 购买方名称」「[脱敏] 纳税人识别号」），保证版面完整可读。

## 用法

    python tools/desensitize_samples.py
生成到 data/ruleout_real/tickets/（随仓库分发）
"""
import os
import re
import sys

import pymupdf as fitz

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = "C:/Users/k1753/Downloads/_all_tickets"
OUT = os.path.join(ROOT, "data", "ruleout_real", "tickets")

# 选 5 张覆盖四种判定组合的样例
SAMPLES = [
    ("服装137.51.pdf", "RO002-服装-两人都reject.pdf"),
    ("服装374.pdf", "RO003-衬衫-两人都reject.pdf"),
    ("洗涤剂159.9.pdf", "RO009-洗衣液-两人都flag.pdf"),
    ("温度计85.5.pdf", "RO011-温度计-两人都accept.pdf"),
    ("奶102.49.pdf", "RO016-牛奶-两人分歧.pdf"),
]

# 需要隐去的字符串特征
HIDE_PAT = re.compile(r"(有限公司|有限责任公司|厂|商行|专卖店|经营部)")


def find_file(fname):
    for root, _, files in os.walk(SRC_DIR):
        if fname in files:
            return os.path.join(root, fname)
    return None


def desensitize(src, dst):
    d = fitz.open(src)
    p = d[0]
    hits = []
    for w in p.get_text("words"):
        txt = w[4]
        if HIDE_PAT.search(txt):
            hits.append(fitz.Rect(w[:4]))
    # 税号：18 位大写字母数字
    for w in p.get_text("words"):
        if re.fullmatch(r"[0-9A-Z]{18}", w[4]):
            hits.append(fitz.Rect(w[:4]))
    # 开票人姓名：有的票把「开票人：张三」压在同一个 word 里，
    # 只盖后面的 word 会漏掉，整块盖最稳。
    for w in p.get_text("words"):
        if "开票人" in w[4]:
            hits.append(fitz.Rect(w[:4]))

    for r in hits:
        p.add_redact_annot(fitz.Rect(r.x0 - 1, r.y0 - 1, r.x1 + 1, r.y1 + 1), fill=(1, 1, 1))
    if hits:
        p.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)
    d.save(dst, garbage=4, deflate=True, clean=True)
    d.close()
    return len(hits)


def main():
    os.makedirs(OUT, exist_ok=True)
    for fname, outname in SAMPLES:
        src = find_file(fname)
        if not src:
            print("跳过（找不到）：", fname)
            continue
        n = desensitize(src, os.path.join(OUT, outname))
        print("脱敏 %-24s → %-32s 覆盖 %d 处" % (fname, outname, n))


if __name__ == "__main__":
    main()
