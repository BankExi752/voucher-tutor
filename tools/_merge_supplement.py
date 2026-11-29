# -*- coding: utf-8 -*-
"""把分散的「补充证据」单页合并成一份带目录的汇编。

为什么合并：材料包内每多一个文件，评委就必须多打开一次；补充页单独编号时
还容易漏看。合并成一份固定页序的册子，并在首页给目录，反而更容易被读全。

页序（固定，便于口头指引"第 X 页"）：
  封面+目录 / P1 双轨架构 / P2 个人消费品盲区 / P3 平台原生化与三方一致性
  / P4 测试账套在线试用 / P5 README 渲染截图

用法：
    python -I merge_supplement.py <out.pdf> <07.pdf> <08.pdf> <09.pdf> <10.pdf> <11.png>
"""
import sys

import pymupdf as fitz

sys.stdout.reconfigure(encoding="utf-8")

FR = fitz.Font(fontfile="C:/Windows/Fonts/msyh.ttc")
FB = fitz.Font(fontfile="C:/Windows/Fonts/msyhbd.ttc")

NAVY = (0x1F / 255, 0x4E / 255, 0x79 / 255)
BLUE = (0x2E / 255, 0x6D / 255, 0xA4 / 255)
GREY = (0x60 / 255, 0x66 / 255, 0x70 / 255)
LGREY = (0xF4 / 255, 0xF5 / 255, 0xF7 / 255)
INK = (0x1F / 255, 0x24 / 255, 0x30 / 255)
WHITE = (1, 1, 1)

TOC = [
    ("P1", "双轨架构说明", "回应「核心判定是不是跑在 AgentArts 上 / 是不是套壳」",
     "7 个 Agent ID、6 节点画布、5 个文件 SHA256、平台执行轨迹"),
    ("P2", "个人消费品盲区修复对照", "盲测发现的 43 张个人消费品发票，修复前后逐类复测",
     "7 类品名全部转待复核，8 项对照零误伤，残余盲区如实披露"),
    ("P3", "平台原生化实测 + 三方标注一致性", "工作流逐节点追踪 / 标注分歧归因 / 工具契约实测",
     "3 票 × 4 节点断言全过；A×D 0.6020、D×C 0.7465；6 个工具 6/6 成功"),
    ("P4", "测试账套在线试用记录", "服务器 cron 每日自动跑批的连续台账（团队自建，非企业账套）",
     "逐日条数/结论分布/耗时/与历史一致率，首日逐条明细"),
    ("P5", "README 本地渲染截图", "仓库 README 与提交包口径一致的可视证据",
     "图内已注明为本地渲染、非 GitHub 网页截图"),
]


def txt(p, x, y, s, size=9, bold=False, color=INK, align="left"):
    f = FB if bold else FR
    w = f.text_length(s, fontsize=size)
    if align == "center":
        x -= w / 2
    elif align == "right":
        x -= w
    tw = fitz.TextWriter(p.rect)
    tw.append((x, y), s, font=f, fontsize=size)
    tw.write_text(p, color=color)
    return w


def wrap(s, size, width, bold=False):
    f = FB if bold else FR
    out, cur = [], ""
    for ch in s:
        if f.text_length(cur + ch, fontsize=size) <= width:
            cur += ch
        else:
            out.append(cur)
            cur = ch
    if cur:
        out.append(cur)
    return out


def cover(doc):
    """封面 + 目录：做成独立一页插在最前。"""
    p = doc.new_page(0, width=595, height=842)
    L, R = 40, 555
    p.draw_rect(fitz.Rect(0, 0, 595, 190), color=None, fill=NAVY)
    txt(p, L, 72, "VoucherTutor", 26, True, WHITE)
    txt(p, L, 112, "补充证据汇编", 22, True, WHITE)
    txt(p, L, 140, "财务凭证多智能体智能复核系统 · 第十一届华为 ICT 大赛创新赛 · 赛道二", 8.6, False, WHITE)
    txt(p, L, 160, "团队：全队躺赢预备队（西南财经大学天府学院）　指导教师：曾月", 8.6, False, WHITE)

    y = 214
    txt(p, L, y, "本册包含 5 份补充证据，按页序对应下面目录。答辩时可直接说「补充细则第 X 页」。", 8.8, False, GREY)

    y += 26
    txt(p, L, y, "目录", 12, True, NAVY)
    p.draw_line((L, y + 6), (R, y + 6), color=NAVY, width=1)
    y += 20
    for tag, title, why, evi in TOC:
        p.draw_rect(fitz.Rect(L, y - 12, L + 30, y + 4), color=None, fill=LGREY, radius=0.2)
        txt(p, L + 8, y, tag, 8.4, True, BLUE)
        txt(p, L + 40, y, title, 10, True, INK)
        y += 13
        for ln in wrap(why, 8, R - L - 40):
            txt(p, L + 40, y, ln, 8, False, GREY)
            y += 10
        for ln in wrap(evi, 7.6, R - L - 40):
            txt(p, L + 40, y, ln, 7.6, False, (0.42, 0.45, 0.50))
            y += 9.4
        y += 12
        p.draw_line((L + 40, y - 7), (R, y - 7), color=(0.90, 0.91, 0.93), width=0.5)

    # 口径提示：合并后最容易被误读的三件事
    y += 6
    p.draw_rect(fitz.Rect(L, y, R, y + 84), color=(0.93, 0.80, 0.55), fill=(0.996, 0.965, 0.925), radius=0.05)
    txt(p, L + 10, y + 16, "读这五页前请先记住", 8.6, True, (0x8A / 255, 0x5A / 255, 0x00))
    notes = [
        "① 人工一致性只有一套：60 条分层子集双人工独立盲标，A×D Kappa = 0.6020；240 条全量的 0.6291 是 AI 辅助 + 人工审阅口径。",
        "② 测试账套（P4）是团队自建的，数据为历史记录回放，不是企业正式账套接入。",
        "③ Demo 使用自签证书：浏览器提示「连接不是私密连接」时点「高级 → 继续前往」；未换可信证书的原因是无独立域名，Let\ufe0fs Encrypt 不签纯 IP。",
    ]
    yy = y + 28
    for s in notes:
        for ln in wrap(s.replace("\ufe0f", "'"), 7.4, R - L - 20):
            txt(p, L + 10, yy, ln, 7.4, False, INK)
            yy += 10

    p.draw_line((L, 800), (R, 800), color=(0.87, 0.88, 0.91), width=0.6)
    txt(p, L, 814, "VoucherTutor · 补充证据汇编 · 2026-11-30", 6.6, False, GREY)
    txt(p, R, 814, "原始单页与数据的生成脚本均在代码仓库", 6.6, False, GREY, "right")
    return p


def add_page_numbers(doc):
    """除封面外，每页右下角加「P1」…「P5」，与目录对应。"""
    n = 0
    for i in range(1, len(doc)):
        n += 1
        pg = doc[i]
        txt(pg, pg.rect.width - 40, pg.rect.height - 16, "P%d" % n, 7, True, BLUE, "right")


def main(out, pdfs, png=None):
    doc = fitz.open()
    for f in pdfs:
        src = fitz.open(f)
        if src.page_count != 1:
            print("警告：%s 有 %d 页，已全部并入" % (f, src.page_count))
        doc.insert_pdf(src)

    if png:
        # 截图页：等比放进 A4，顶部留标题，底部留说明
        pg = doc.new_page(width=595, height=842)
        txt(pg, 40, 44, "README 本地渲染截图", 13, True, NAVY)
        txt(pg, 40, 60, "仓库 README.md 与该版本代码同源；图内已注明为本地渲染，非 GitHub 网页截图", 7.6, False, GREY)
        pg.draw_line((40, 68), (555, 68), color=NAVY, width=1.1)
        pix = fitz.Pixmap(png)
        # 截图是 2 倍缩放的长图，按可用宽度等比缩放
        avail_w, avail_h = 515, 842 - 80 - 60
        scale = min(avail_w / pix.width, avail_h / pix.height)
        w, h = pix.width * scale, pix.height * scale
        rect = fitz.Rect(40, 80, 40 + w, 80 + h)
        pg.insert_image(rect, pixmap=pix, keep_proportion=True)
        pg.draw_rect(rect, color=(0.85, 0.87, 0.90), width=0.6)
        txt(pg, 40, 80 + h + 16, "截图由 tools/_readme_render.py 从仓库 README.md 渲染生成（与原文件逐字一致，可对照仓库核对）。", 7, False, GREY)

    cover(doc)
    add_page_numbers(doc)

    doc.set_metadata({
        "title": "VoucherTutor 补充证据汇编",
        "author": "全队躺赢预备队（西南财经大学天府学院）",
        "subject": "第十一届华为ICT大赛创新赛 赛道二 补充证据",
        "keywords": "AgentArts, 多智能体, 凭证复核, 补充证据",
    })
    doc.subset_fonts()
    doc.save(out, garbage=4, deflate=True)
    print("生成", out, "| 共", len(doc), "页（封面+5 份）")


if __name__ == "__main__":
    out = sys.argv[1]
    rest = sys.argv[2:]
    pdfs = [x for x in rest if x.lower().endswith(".pdf")]
    pngs = [x for x in rest if x.lower().endswith(".png")]
    main(out, pdfs, pngs[0] if pngs else None)
