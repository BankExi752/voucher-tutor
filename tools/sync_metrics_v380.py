# -*- coding: utf-8 -*-
"""v3.8.0 后同步 PDF 材料口径：0.979 → 0.992、留出集 96.0% → 95.0%。

本次变化（2026-12-02 重算，见 tools/recompute_report_with_fallback.py）：
  权威口径 acc 0.979 → 0.992（238/240）/ macro-F1 0.979 → 0.992
  FPR 0.033 → 0.017 / FNR 0.006 → 0.000
  四基线 0.771/0.725/0.900/0.988 → 0.783/0.725/0.903/0.992
  留出集 96.0% → 95.0%（95/100）

沿用上一轮的坑规避方式（docs 里记过三次踩坑）：
  · apply_redactions 必须显式 text=PDF_REDACT_TEXT_REMOVE（默认是"不擦字"）；
  · 逐页擦除、单独落盘、重新打开再写；
  · 写前断言旧串已消失，写后断言旧串不在。
"""
import os
import sys

import pymupdf as fitz

sys.stdout.reconfigure(encoding="utf-8")

REG = "C:/Windows/Fonts/msyh.ttc"
BOLD = "C:/Windows/Fonts/msyhbd.ttc"
BASE = "C:/Users/k1753/Desktop"
TARGETS = [
    "02-必交-设计方案-终版-v2.pdf",
    "05-必交-材料汇编-终版.pdf",
    "补充证据汇编.pdf",
]

# 顺序敏感：整串在前，单值在后，避免"97.9%"被"0.979"的替换绕开
RULES = [
    # ---- 准确率 / F1 ----
    ("97.9% / macro-F1 0.979", "99.2% / macro-F1 0.992"),
    ("acc 0.979 / macro-F1 0.979", "acc 0.992 / macro-F1 0.992"),
    ("acc 0.979 / F1 0.979", "acc 0.992 / F1 0.992"),
    ("240 题权威口径准确率 · F1 0.979", "240 题权威口径准确率 · F1 0.992"),
    ("准确率 97.9%（240 题，F1 0.979）", "准确率 99.2%（240 题 = 238/240，F1 0.992）"),
    ("240 题准确率 97.9%", "240 题准确率 99.2%（238/240）"),
    ("97.9%", "99.2%"),
    ("0.979", "0.992"),
    # ---- FPR / FNR ----
    ("FPR 0.033 / FNR 0.006", "FPR 0.017 / FNR 0.000"),
    ("FPR 0.033", "FPR 0.017"),
    ("FNR 0.006", "FNR 0.000"),
    ("误报率 1.7%", "误报率 1.7%"),   # 不变，占位说明
    # ---- 四基线 ----
    ("0.771 / 0.725 / 0.900 / 0.988", "0.783 / 0.725 / 0.903 / 0.992"),
    ("0.988（代理口径）/ 0.979", "0.988（代理口径）/ 0.992"),
    # ---- 留出集 ----
    ("留出集 96.0%", "留出集 95.0%"),
    ("96.0% 留出集", "95.0% 留出集"),
    ("96.0%", "95.0%"),
    ("4 条失败全为更保守方向", "5 条失败全为更保守方向"),
]


def _norm(t):
    """PDF 里的全角空格（　）会挡掉所有含空格的匹配，统一成普通空格。"""
    return t.replace("　", " ")


def new_text(old):
    # 先在规范化后的文本上替换，再按原长度把全角空格换回去
    t = _norm(old)
    for a, b in RULES:
        if a in t:
            t = t.replace(a, b)
    return t


def old_tokens(text):
    flat = text.replace("\xa0", " ")
    # 占位规则没有替换含义，不参与校验
    return [a for a, b in RULES if a != b and a in flat]


def process(path, name):
    d = fitz.open(path)
    todo = []
    for pno, page in enumerate(d):
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    old = span["text"].replace("\xa0", " ")
                    new = new_text(old)
                    if new == old:
                        continue
                    todo.append((pno, fitz.Rect(span["bbox"]), old, new,
                                 span["size"], "Bold" in span["font"], span["color"]))
    if not todo:
        print("%s：无需修改" % name)
        d.close()
        return 0

    cur = path + ".s1"
    d.save(cur, garbage=3, deflate=True)
    d.close()

    for pno in sorted({t[0] for t in todo}):
        d = fitz.open(cur)
        page = d[pno]
        for t in todo:
            if t[0] != pno:
                continue
            r = t[1]
            page.add_redact_annot(fitz.Rect(r.x0 - 1, r.y0 - 2, r.x1 + 1, r.y1 + 2))
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=0,
                              text=fitz.PDF_REDACT_TEXT_REMOVE)
        d.save(cur + ".n", garbage=3, deflate=True)
        d.close()
        os.replace(cur + ".n", cur)

    chk = fitz.open(cur)
    left = []
    for pno in sorted({t[0] for t in todo}):
        left.extend([(pno, a) for a in old_tokens(chk[pno].get_text())])
    chk.close()
    if left:
        os.remove(cur)
        raise SystemExit("%s 擦除失败：%s" % (name, left[:5]))

    d = fitz.open(cur)
    for pno, rect, old, new, size, bold, color in todo:
        page = d[pno]
        rgb = (((color >> 16) & 255) / 255, ((color >> 8) & 255) / 255, (color & 255) / 255)
        page.insert_text((rect.x0, rect.y1 - size * 0.22), new, fontsize=size,
                         fontfile=BOLD if bold else REG,
                         fontname="FB" if bold else "FR", color=rgb)
    d.save(cur + ".n", garbage=3, deflate=True)
    d.close()
    os.replace(cur + ".n", path)
    os.remove(cur)

    chk = fitz.open(path)
    bad = []
    for pno in sorted({t[0] for t in todo}):
        bad.extend([(pno, a) for a in old_tokens(chk[pno].get_text())])
    chk.close()
    if bad:
        raise SystemExit("%s 写入后仍有旧串：%s" % (name, bad[:5]))

    print("%s：改 %d 处，校验通过" % (name, len(todo)))
    return len(todo)


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    grand = 0
    for name in TARGETS:
        if only and only not in name:
            continue
        path = os.path.join(BASE, name)
        if not os.path.exists(path):
            print("%s：不存在，跳过" % name)
            continue
        grand += process(path, name)
    print("合计 %d 处" % grand)


if __name__ == "__main__":
    main()
