# -*- coding: utf-8 -*-
"""把《真实数据使用与脱敏说明》转成一页 PDF（随提交包分发）。"""
import re
import sys

import pymupdf as f

sys.stdout.reconfigure(encoding="utf-8")

MD = "docs/真实数据使用与脱敏说明.md"
OUT = "参赛材料/真实数据使用与脱敏说明.pdf"
REG = "C:/Windows/Fonts/msyh.ttc"
BOLD = "C:/Windows/Fonts/msyhbd.ttc"
NAVY = (0x1F / 255, 0x4E / 255, 0x79 / 255)
INK = (0.12, 0.14, 0.19)
GREY = (0.42, 0.45, 0.50)


def strip_md(s):
    """去掉 **粗体** 与 `代码` 标记，PDF 里不做富文本。"""
    s = re.sub(r"\*\*(.+?)\*\*", r"", s)
    s = re.sub(r"`([^`]*)`", r"", s)
    s = s.replace("≥", ">=")
    return s


def main():
    text = open(MD, encoding="utf-8").read()
    doc = f.open()
    p = doc.new_page(width=595, height=842)
    L, R = 44, 551
    y = 50
    fn = f.Font(fontfile=REG)
    fr = f.Font(fontfile=REG)
    fb = f.Font(fontfile=BOLD)
    n = 0

    tws = []          # (TextWriter, font)

    def T(x, yy, s, size=8.4, bold=False, color=INK):
        tw = f.TextWriter(p.rect)
        tw.append((x, yy), s, font=(fb if bold else fr), fontsize=size)
        tw.write_text(p, color=color)

    def wrap(s, size, width):
        out, cur = [], ""
        for ch in s:
            if fn.text_length(cur + ch, fontsize=size) > width:
                out.append(cur)
                cur = ch
            else:
                cur += ch
        return out + ([cur] if cur else [])

    for line in text.splitlines():
        t = line.rstrip()
        if not t:
            y += 5
            continue
        if t.startswith("```"):
            continue
        if t.startswith("# "):
            T(L, y, strip_md(t[2:]), 14, True, NAVY)
            y += 22
        elif t.startswith("## "):
            y += 4
            T(L, y, strip_md(t[3:]), 10, True, NAVY)
            y += 15
        elif t.startswith("> "):
            for ln in wrap(strip_md(t[2:]), 7.6, R - L - 12):
                T(L + 8, y, ln, 7.6, False, GREY)
                y += 10
            y += 2
        elif t.startswith("|"):
            cells = [strip_md(c.strip()) for c in t.strip("|").split("|")]
            if set("".join(cells)) <= set("-: "):
                continue
            T(L, y, " | ".join(cells), 7.0, False, INK)
            y += 10.5
        elif re.match(r"^(- |\d\. )", t):
            s = strip_md(t)
            for i, ln in enumerate(wrap(s, 7.8, R - L - 14)):
                T(L + 8 if i == 0 else L + 14, y, ln, 7.8, False, INK)
                y += 10.6
        elif t.startswith("    "):
            T(L + 12, y, strip_md(t.strip()), 7.2, False, (0.30, 0.34, 0.40))
            y += 9.6
        else:
            for ln in wrap(strip_md(t), 8.2, R - L):
                T(L, y, ln, 8.2, False, INK)
                y += 11.2
        if y > 790:
            p = doc.new_page(width=595, height=842)
            y = 50

    p.draw_line((L, 805), (R, 805), color=(0.87, 0.88, 0.91), width=0.6)
    T(L, 817, "VoucherTutor · 真实数据使用与脱敏说明 · 2026-12-02", 6.6, False, GREY)
    # 先落盘，再在**独立会话**里对已落盘文件做子集化。
    # 同一会话里 sub 完再写会丢掉后写入的字形（顿号/引号变方框）。
    doc.save(OUT + ".raw", garbage=4, deflate=True)
    doc.close()
    d2 = f.open(OUT + ".raw")
    d2.subset_fonts()
    d2.save(OUT, garbage=4, deflate=True, clean=True)
    d2.close()
    import os
    os.remove(OUT + ".raw")
    print("生成", OUT)



if __name__ == "__main__":
    main()
