# -*- coding: utf-8 -*-
"""把参赛材料/设计方案.html 导出为 A4 PDF（Chromium 打印引擎）。

为什么用无头 Chromium 而不是 weasyprint：
  设计方案的版式大量依赖 CSS grid / flex / 渐变 / page-break，
  Chromium 的打印引擎与浏览器渲染一致，出来的 PDF 与评委在浏览器里看到的一致；
  weasyprint 对 grid 支持不完整，会错版。

用法：
  python3 tools/export_design_pdf.py                 # 默认输出参赛材料/设计方案.pdf
  python3 tools/export_design_pdf.py --out xxx.pdf
  python3 tools/export_design_pdf.py --check          # 只校验 HTML 结构，不出 PDF
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "参赛材料", "设计方案.html")
DEFAULT_OUT = os.path.join(ROOT, "参赛材料", "设计方案.pdf")


def check_html(path):
    """结构体检：标签配平 + 关键内容存在性。"""
    with open(path, encoding="utf-8") as f:
        h = f.read()
    problems = []
    for tag in ("section", "table", "tr", "div"):
        o = h.count("<%s" % tag)
        c = h.count("</%s>" % tag)
        if o != c:
            problems.append("标签 <%s> 开 %d 闭 %d 不配平" % (tag, o, c))
    must = ["评委视角自我审计", "P1.8", "deep_review", "compliance/check",
            "challenger_value", "independent_annotator", "744ms", "离线兜底"]
    for m in must:
        if m not in h:
            problems.append("缺少关键内容: %s" % m)
    if "v3.2" in h:
        problems.append("仍有旧版本号 v3.2 未更新")
    print("HTML 体检：%d 项检查，%s" % (len(must) + 4,
          "全部通过" if not problems else "发现 %d 个问题" % len(problems)))
    for p in problems:
        print("  [x] %s" % p)
    return not problems


async def export(src, out):
    from playwright.async_api import async_playwright
    url = "file:///" + src.replace("\\", "/")
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox", "--font-render-hinting=none"])
        pg = await b.new_page()
        await pg.goto(url, wait_until="networkidle", timeout=90000)
        await pg.wait_for_timeout(1800)
        # 打印前把背景色强制打印出来（否则深色块会丢色）
        await pg.emulate_media(media="print")
        await pg.pdf(
            path=out,
            format="A4",
            print_background=True,
            margin={"top": "10mm", "bottom": "10mm", "left": "9mm", "right": "9mm"},
            display_header_footer=True,
            header_template="<div></div>",
            footer_template=(
                '<div style="width:100%;font-size:7.5px;color:#8a93a5;'
                'font-family:Segoe UI,Arial,sans-serif;padding:0 9mm;'
                'display:flex;justify-content:space-between;">'
                '<span>VoucherTutor · 财务凭证多智能体智能复核系统 · '
                '第十一届华为 ICT 大赛创新赛赛题二</span>'
                '<span class="pageNumber"></span></div>'
            ),
        )
        await b.close()
    print("PDF 已生成：%s（%.2f MB）" % (out, os.path.getsize(out) / 1024.0 / 1024.0))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(SRC):
        print("[x] 找不到 %s" % SRC)
        return 1
    ok = check_html(SRC)
    if args.check:
        return 0 if ok else 1
    if not ok:
        print("[!] HTML 体检未通过，但仍继续导出（请人工复核）")
    asyncio.run(export(SRC, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
