# -*- coding: utf-8 -*-
"""整页重画《补充证据汇编》封面。

为什么推倒重画：经过多轮叠加修改，封面上 P5–P9 各有两三层未清除的旧文字
（同一行出现两次以上），再打补丁只会越修越乱。这里保留顶部横幅位图，
其余按数据一次画完。
"""
import os
import sys

import pymupdf as fitz

sys.stdout.reconfigure(encoding="utf-8")

import os
P = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "参赛材料", "补充证据汇编.pdf")

FR = fitz.Font(fontfile="C:/Windows/Fonts/msyh.ttc")
FB = fitz.Font(fontfile="C:/Windows/Fonts/msyhbd.ttc")

NAVY = (0x1F / 255, 0x4E / 255, 0x79 / 255)
BLUE = (0x2E / 255, 0x6D / 255, 0xA4 / 255)
GREY = (0x60 / 255, 0x66 / 255, 0x70 / 255)
INK = (0x1F / 255, 0x24 / 255, 0x30 / 255)
MUTE = (0.44, 0.47, 0.52)
LGREY = (0xF4 / 255, 0xF5 / 255, 0xF7 / 255)
WARM = (0.996, 0.965, 0.925)
WARM_BD = (0.93, 0.80, 0.55)
WARM_T = (0x8A / 255, 0x5A / 255, 0.0)
LINE = (0.90, 0.91, 0.93)

TOC = [
    ("P1", "双轨架构说明", "7 个 Agent ID、画布、5 个文件 SHA256、平台执行轨迹"),
    ("P2", "个人消费品盲区修复对照", "43 张发票逐类复测；7 类品名转待复核，8 项对照零误伤"),
    ("P3", "平台原生化实测 + 三方标注一致性", "3 票 × 4 节点全过；A×D 0.6020；6 个工具 6/6 成功"),
    ("P4", "AgentArts 平台截图 ∙ 全部 82 条规则", "8 节点画布 + 坏票 reject 112ms / 好票 accept 97ms"),
    ("P5", "AgentArts 工作流结构 ∙ 8 节点", "按画布 DOM 真实坐标重绘；五层裁决 reject 58ms"),
    ("P6", "测试账套在线试用记录", "逐日条数 / 结论分布 / 耗时 / 与历史一致率（团队自建）"),
    ("P7", "README 本地渲染截图", "仓库 README 与提交包口径一致；已注明非 GitHub 截图"),
    ("P8", "兜底策略 ∙ 主动把 FPR 提到 3.3%", "规则外误放行 32%→0%，月增约 41 张转人工"),
    ("P9", "真实发票双人盲标 ∙ 42 张全量真值", "系统自读票面；42 张误放行仅 2.6%–5.1%，准确率 47.6%–50.0%；两套票面都报"),
]

NOTES = [
    "① 人工一致性有两套，不可混用：自建集 60 条子集 A×D Kappa = 0.6020；",
    "  真实票据 111 张双人 Kappa = 0.2420（P9，轻微一致）。",
    "② 82 条规则与五层裁决都已在 AgentArts 代码节点内执行（P4、P5），与仓库对拍一致。",
    "③ 测试账套（P6）是团队自建的，不是企业正式账套接入。",
    "④ FPR 3.3% 含 P8 的主动兜底（只把 accept 改 flag），不是规则误报。",
    "⑤ 准确率 99.2% 来自自建 240 题，不能外推。真实发票 42 张：误放行 2.6%–5.1%，准确率 47.6%–50.0%（P9）。",
]


def main():
    d = fitz.open(P)
    old = d[0]
    W, H = old.rect.width, old.rect.height

    # 抄横幅（含标题与队伍信息）
    banner = old.get_pixmap(dpi=200, clip=fitz.Rect(0, 0, W, 196))
    banner.save("_banner.png")

    out = fitz.open()
    p = out.new_page(width=W, height=H)
    p.insert_image(fitz.Rect(0, 0, W, 196), filename="_banner.png")

    def T(x, y, s, size, bold, color):
        tw = fitz.TextWriter(p.rect)
        tw.append((x, y), s, font=(FB if bold else FR), fontsize=size)
        tw.write_text(p, color=color)

    T(40, 215, "本册包含 9 份补充证据，按页序对应下面目录。答辩时可直接说「补充细则第 X 页」。",
      8.6, False, GREY)

    y = 240.0
    for tag, title, sub in TOC:
        p.draw_rect(fitz.Rect(40, y - 11, 68, y + 3), color=None, fill=LGREY)
        T(46.5, y - 0.5, tag, 8.2, True, BLUE)
        T(78, y + 1.0, title, 9.2, True, INK)
        T(78, y + 11.5, sub, 7.2, False, GREY)
        p.draw_line((78, y + 16.5), (555, y + 16.5), color=LINE, width=0.5)
        y += 33.0

    # 说明块
    by = y + 16
    p.draw_rect(fitz.Rect(40, by, 555, by + 108), color=WARM_BD, fill=WARM, radius=0.03, width=1.0)
    T(50, by + 17, "读这九页前请先记住", 8.6, True, WARM_T)
    yy = by + 35
    for n in NOTES:
        T(50, yy, n, 7.0, False, INK)
        yy += 12.2

    # 页脚
    p.draw_line((40, 800), (555, 800), color=(0.87, 0.88, 0.91), width=0.6)
    T(40, 812, "VoucherTutor · 补充证据汇编 · 2026-12-01", 6.8, False, GREY)
    T(433, 812, "原始单页与数据的生成脚本均在代码仓库", 6.8, False, GREY)

    # 用新封面替换第 0 页，其余原样
    out.insert_pdf(d, from_page=1, to_page=d.page_count - 1)
    d.close()
    out.save(P, garbage=4, deflate=True, clean=True)
    out.close()
    os.remove("_banner.png")

    q = fitz.open(P)
    print("页数", q.page_count)
    q[0].get_pixmap(dpi=110).save(os.path.join(os.path.dirname(P), "_cov_new.png"))
    q.close()


if __name__ == "__main__":
    main()
