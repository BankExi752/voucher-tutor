# -*- coding: utf-8 -*-
"""把「未知场景兜底」后的权威口径同步到必交材料。

只改兜底确实影响的数字，其余一律不动：
  0.975 → 0.971   权威口径 accuracy
  0.974 → 0.970   权威口径 macro-F1
  FPR 0.017 → 0.033
  97.5% → 97.1%
不动 0.988（代理口径，与本次兜底无关）。

## 严格执行三段式（前面踩过的坑）

  · apply_redactions 必须显式 text=PDF_REDACT_TEXT_REMOVE（默认值不擦字）；
  · 擦除后单独落盘、重新打开再写，否则同一 doc 内绘制会把旧文字重建回来；
  · 写之前断言「这一页的旧串已经没了」，写之后断言「旧串不在」。

依据：data/eval_report_fallback.json（240 条里仅 E42 被兜底改判）。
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
]

# 顺序敏感：长串在前
RULES = [
    ("acc 0.975 / macro-F1 0.974", "acc 0.971 / macro-F1 0.970"),
    ("0.975 / macro-F1 0.974", "0.971 / macro-F1 0.970"),
    ("240 题权威口径准确率 · F1 0.974", "240 题权威口径准确率 · F1 0.970"),
    ("97.5%", "97.1%"),
    ("FPR 0.017", "FPR 0.033"),
    ("macro-F1 0.974", "macro-F1 0.970"),
    ("F1 0.974", "F1 0.970"),
    ("acc 0.975", "acc 0.971"),
]


def new_text(old):
    t = old
    for a, b in RULES:
        t = t.replace(a, b)
    return t


def old_tokens(text):
    """这一页里属于「待替换旧值」的串。"""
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

        # ---- 第一步：逐页擦除并落盘
        # 同一页叠多个 redact 标注时 apply_redactions 会整页失效，
        # 所以按页拆开：每次只开本页标注、立即应用、单独落盘。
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

        # ---- 断言：旧串已消失
        chk = fitz.open(path + ".s1")
        left = []
        for pno in sorted({t[0] for t in todo}):
            left.extend([(pno, a) for a in old_tokens(chk[pno].get_text())])
        chk.close()
        if left:
            os.remove(path + ".s1")
            raise SystemExit("%s 擦除失败，残留：%s" % (name, left[:5]))

        # ---- 第二步：重新打开写入
        d = fitz.open(path + ".s1")
        for pno, rect, old, new, size, bold, color in todo:
            page = d[pno]
            rgb = (((color >> 16) & 255) / 255, ((color >> 8) & 255) / 255, (color & 255) / 255)
            page.insert_text((rect.x0, rect.y1 - size * 0.22), new, fontsize=size,
                             fontfile=BOLD if bold else REG,
                             fontname="FB" if bold else "FR", color=rgb)
        d.save(path + ".s2", garbage=3, deflate=True)
        d.close()
        os.replace(path + ".s2", path)
        os.remove(path + ".s1")

        # ---- 断言：旧串不在
        chk = fitz.open(path)
        bad = []
        for pno in sorted({t[0] for t in todo}):
            bad.extend([(pno, a) for a in old_tokens(chk[pno].get_text())])
        chk.close()
        if bad:
            raise SystemExit("%s 写入后仍有旧串：%s" % (name, bad[:5]))

        for pno, rect, old, new, *_ in todo:
            print("  p%-2d %-40s → %s" % (pno, old[:40], new[:40]))
        print("%s：改 %d 处，校验通过" % (name, len(todo)))
        grand += len(todo)
    print("合计 %d 处" % grand)


if __name__ == "__main__":
    main()
