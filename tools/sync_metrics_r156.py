# -*- coding: utf-8 -*-
"""R156 上线后，把「82 条规则」与「新权威口径」同步到全部 PDF 材料。

本次变化：
  规则 81 → 82（启用 80 + 停用 2；参与判定 74 → 75）
  权威口径 acc 0.971→0.979 / macro-F1 0.970→0.979 / FPR 0.033 不变 / FNR 0.022→0.006

严格执行三段式（踩过的坑）：
  · apply_redactions 必须显式 text=PDF_REDACT_TEXT_REMOVE；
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
    "06-必交-证据链文档-附截图.pdf",
    "补充证据汇编.pdf",
]

# 顺序敏感：长串在前
RULES = [
    # ---- 规则数 ----
    ("81 条 = 启用 79 + 停用 2", "82 条 = 启用 80 + 停用 2"),
    ("81 条 = 启用 79", "82 条 = 启用 80"),
    ("启用 79 中 5 条 info 不计入判定，实际参与 74 条", "启用 80 中 5 条 info 不计入判定，实际参与 75 条"),
    ("74 条参与判定", "75 条参与判定"),
    ("81 条规则", "82 条规则"),
    ("81 条可执行规则", "82 条可执行规则"),
    ("81 条财务规则", "82 条财务规则"),
    ("81 条可解释规则", "82 条可解释规则"),
    ("81 条（", "82 条（"),
    ("81 规则", "82 规则"),
    ("81 条", "82 条"),
    # ---- 权威口径 ----
    ("acc 0.971 / macro-F1 0.970", "acc 0.979 / macro-F1 0.979"),
    ("0.971 / macro-F1 0.970", "0.979 / macro-F1 0.979"),
    ("240 题权威口径准确率 · F1 0.970", "240 题权威口径准确率 · F1 0.979"),
    ("97.1%", "97.9%"),
    ("FPR 0.033 / FNR 0.022", "FPR 0.033 / FNR 0.006"),
    ("FNR 0.022", "FNR 0.006"),
    ("macro-F1 0.970", "macro-F1 0.979"),
    ("F1 0.970", "F1 0.979"),
    ("acc 0.971", "acc 0.979"),
]


def new_text(old):
    t = old
    for a, b in RULES:
        if a in t:
            t = t.replace(a, b)
    return t


def old_tokens(text):
    flat = text.replace("\xa0", " ")
    return [a for a, _ in RULES if a in flat]


def main():
    grand = 0
    for name in TARGETS:
        path = os.path.join(BASE, name)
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
            continue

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
        grand += len(todo)
    print("合计 %d 处" % grand)


if __name__ == "__main__":
    main()
