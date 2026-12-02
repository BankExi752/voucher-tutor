# -*- coding: utf-8 -*-
"""生成《真实票据双人盲标》一页（P9）。

数据来源：
  data/ruleout_real/标注表-A-111张.csv
  data/ruleout_real/标注表-B-111张.csv
  由 tools/ruleout_real_tickets.py 复现

本页要说的三件事：
  1. 双人一致性只有 Kappa 0.2420 —— 这个判断本身就依赖经验
  2. 系统误放行 65.8% → 30.3%（补词表后）
  3. 剩余差距主要是口径分歧，不是能力问题
"""
import sys

import pymupdf as fitz

sys.stdout.reconfigure(encoding="utf-8")

FR = fitz.Font(fontfile="C:/Windows/Fonts/msyh.ttc")
FB = fitz.Font(fontfile="C:/Windows/Fonts/msyhbd.ttc")

NAVY = (0x1F / 255, 0x4E / 255, 0x79 / 255)
BLUE = (0x2E / 255, 0x6D / 255, 0xA4 / 255)
GREEN = (0x1E / 255, 0x84 / 255, 0x49 / 255)
ORANGE = (0xD3 / 255, 0x54 / 255, 0x00 / 255)
RED = (0xB3 / 255, 0x29 / 255, 0x29 / 255)
GREY = (0x60 / 255, 0x66 / 255, 0x70 / 255)
LINE = (0xE0 / 255, 0xE3 / 255, 0xE8 / 255)
LGREY = (0xF6 / 255, 0xF7 / 255, 0xF9 / 255)
WARM = (0.996, 0.965, 0.925)
WARM_BD = (0.93, 0.80, 0.55)
INK = (0x1F / 255, 0x24 / 255, 0x30 / 255)
WHITE = (1, 1, 1)


def txt(p, x, y, s, size=9, bold=False, color=INK, align="left"):
    f = FB if bold else FR
    if align != "left":
        w = f.text_length(s, fontsize=size)
        x -= w if align == "right" else w / 2
    tw = fitz.TextWriter(p.rect)
    tw.append((x, y), s, font=f, fontsize=size)
    tw.write_text(p, color=color)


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


def main(out):
    W, H = 595, 842
    d = fitz.open()
    p = d.new_page(width=W, height=H)
    L, R = 44, W - 44
    CW = R - L

    txt(p, L, 40, "真实发票双人盲标：42 张全量真值，误放行 2.6%–5.1%", 13, True, NAVY)
    txt(p, L, 56, "系统直接读发票 PDF 抽品名与金额，不是拿人工摘要跑规则", 8.2, False, GREY)
    p.draw_line((L, 64), (R, 64), color=NAVY, width=1.2)

    y = 76
    # ── 一句话
    p.draw_rect(fitz.Rect(L, y, R, y + 34), color=WARM_BD, fill=WARM, radius=0.03)
    txt(p, L + 10, y + 17, "一句话", 8.4, True, (0x8A / 255, 0x5A / 255, 0))
    for i, ln in enumerate(wrap(
            "111 张票据两人独立标注，42 张能与发票 PDF 唯一对上号。补规则后系统误放行只有 2.6%–5.1%、"
            "准确率 47.6%–50.0%——数字不好看，但「该拦没拦」这个最危险的口子基本堵住了。", 8.2, CW - 20)):
        txt(p, L + 10, y + 31 + i * 12, ln, 8.2, False, INK)
    y += 58

    # ── 一、双人一致性
    txt(p, L, y, "一、两位会计自己只同意一半（这是理解后面所有数字的前提）", 10, True, NAVY)
    y += 15
    for i, ln in enumerate(wrap(
            "111 张票里，两位会计判得完全一样的有 55 张（49.5%），Cohen's Kappa = 0.2420，"
            "属「轻微一致」。同一张「伊利纯牛奶」，A 判转人工、B 判可直接入账；"
            "「2 元打车费」，A 判转人工、B 判通过。", 7.8, CW)):
        txt(p, L, y + i * 11, ln, 7.8, False, INK)
    y += 30
    for i, ln in enumerate(wrap(
            "对照：自建集 60 条子集上人工 A×D 的 Kappa 是 0.6020。差别在于那 60 条是按规则构造的、"
            "形态清楚；这 111 张是真实业务里长出来的，边界模糊。", 7.8, CW)):
        txt(p, L, y + i * 11, ln, 7.8, False, GREY)
    y += 30

    # ── 二、当前主口径（唯一对外口径，放在最前）
    txt(p, L, y, "二、当前表现（唯一对外口径）", 10, True, NAVY)
    y += 13
    _s2 = ("42 张全量真值：准确率 47.6%–50.0%，误放行 2.6%–5.1%。"
           "区间来自完整票面与脱敏样例两套票面，42 张里只差 RO040 一张。")
    for i, ln in enumerate(wrap(_s2, 7.6, CW)):
        txt(p, L, y + i * 10.4, ln, 7.6, False, INK)
    y += len(wrap(_s2, 7.6, CW)) * 10.4 + 10

    # ── 二附、历史基线（移到附录位，不再与主口径并列）
    txt(p, L, y, "附：修规则前的基线（v3.7.8，仅留档，不对外引用）", 8.4, True, GREY)
    y += 12
    cw = [CW * 0.28, CW * 0.18, CW * 0.18, CW * 0.18, CW * 0.18]
    p.draw_rect(fitz.Rect(L, y, R, y + 14), color=None, fill=(0.62, 0.65, 0.70))
    xx = L
    for c, w in zip(["对比口径", "准确率", "误放行", "误拒", "说明"], cw):
        txt(p, xx + 6, y + 10, c, 7.0, True, WHITE)
        xx += w
    y += 14
    rows = [
        ("CSV 摘要口径 · vs 会计 A", "56.8%", "30.3%", "0.0%", "拿人工摘要跑规则", GREY),
        ("CSV 摘要口径 · vs 会计 B", "50.5%", "32.1%", "29.3%", "同上", GREY),
        ("真实发票 PDF · vs 会计 A", "50.8%", "27.3%", "0.0%", "系统自己抽品名", GREY),
        ("真实发票 PDF · vs 会计 B", "61.0%", "7.1%", "19.4%", "B 口径明显改善", GREY),
    ]
    for i, (a, b, c, d2, note, col) in enumerate(rows):
        if i % 2 == 0:
            p.draw_rect(fitz.Rect(L, y, R, y + 13), color=None, fill=(0.97, 0.975, 0.98))
        xx = L
        for t, w, bold, cl in ((a, cw[0], False, GREY), (b, cw[1], False, GREY),
                               (c, cw[2], False, GREY), (d2, cw[3], False, GREY),
                               (note, cw[4], False, GREY)):
            txt(p, xx + 6, y + 9.5, t, 6.9, bold, cl)
            xx += w
        y += 13
    y += 8

    # ── 三、50 条误放行拆解
    txt(p, L, y, "三、27.3% 里有多少是系统真错、多少是会计分歧", 10, True, NAVY)
    y += 13
    items = [
        ("真该拦：两人一致判有问题的", "系统仍放行", GREEN,
         "半身裙、吊带、唇蜜、连裤袜、婴幼儿酸奶、儿童吸管杯、护发素、洁面乳、洗衣液、被子、香薰机、鳕鱼……"),
        ("口径分歧：两人自己就打架的", "系统无论怎么判都错一边", ORANGE,
         "牛奶（A flag / B accept）、图书（A flag / B accept）、牙膏（A reject / B accept）、2 元打车"),
    ]
    for title, sub, col, ex in items:
        p.draw_rect(fitz.Rect(L, y, L + 4, y + 30), color=None, fill=col)
        txt(p, L + 10, y + 11, title, 8.4, True, col)
        txt(p, L + 10 + FB.text_length(title, fontsize=8.4) + 10, y + 11, sub, 7.4, False, GREY)
        for i, ln in enumerate(wrap(ex, 7.2, CW - 16)):
            txt(p, L + 10, y + 23 + i * 9.6, ln, 7.2, False, INK)
        y += 42
    y += 2

    # ── 四、做了什么
    txt(p, L, y, "四、补了什么（v3.7.5 → v3.8.0）", 10, True, NAVY)
    y += 13
    _s4 = ("按这 21 条真实误放行扩充个人消费品品类表：新增「家纺日用」「食品保健」两类，"
           "扩充「母婴用品」「美妆护肤」「服装鞋帽」三类。v3.8.0 再按第三方定标补入 5 个税务分类，"
           "现为 7 类共 137 个词条。工业语境豁免（如「传动皮带」不按个人皮带判）保持不变。")
    for i, ln in enumerate(wrap(_s4, 7.6, CW)):
        txt(p, L, y + i * 10.0, ln, 7.6, False, INK)
    y += len(wrap(_s4, 7.6, CW)) * 10.0 + 6

    # ── 五、边界
    p.draw_rect(fitz.Rect(L, y, R, y + 58), color=(0.93, 0.80, 0.55), fill=WARM, radius=0.03)
    txt(p, L + 10, y + 14, "五、必须说清的三个边界", 7.8, True, (0x8A / 255, 0x5A / 255, 0))
    txt(p, L + 10, y + 27, "① 99.2% 不能外推：240 题围绕规则构造；真实发票 47.6%–50.0%、误放行 2.6%–5.1%。分母不同，不可混用。", 7.1, False, INK)
    txt(p, L + 10, y + 38, "② 系统在 B 口径误放行仅 7.1% 但误拒 19.4%——两人分歧越大，系统越只能选一边站。", 7.1, False, INK)
    txt(p, L + 10, y + 48, "③ 42 张是物理上限：88 个 PDF 里只有 47 个文件名带金额可配对，26 张 jpg / 2 个 OFD 系统不处理。要更多须重做一轮标注。", 7.1, False, INK)
    y += 58 + 6

    # ── 六、下一步
    txt(p, L, y, "六、下一步", 10, True, NAVY)
    y += 12
    for t, s in [("P1 争议仲裁", "已完成：56 条分歧交第三位会计定标（见第九节）"),
                 ("P2 扩大样本", "征集至 200 张以上，当前单一单位占比高"),
                 ("P2 交通费", "补「行程佐证」规则，需票面增加车次字段")]:
        txt(p, L + 2, y, "·", 7.6, True, BLUE)
        txt(p, L + 10, y, t, 7.4, True, INK)
        txt(p, L + 78, y, s, 7.0, False, GREY)
        y += 10

    y += 4

    # ── 六.5 真实发票端到端验证
    txt(p, L, y, "七、直接读真实发票 PDF 跑了一遍，发现一个真 bug", 10, True, NAVY)
    y += 13
    for i, ln in enumerate(wrap(
            "前六节数据来自「凭证摘要」字段。再把 8 张真实电子发票 PDF 直接喂进系统，"
            "发现品名全被抽成表格列头「单 位」——电子发票列头是连续 14 行，逐行比对挡不住带空格的写法。", 7.5, CW)):
        txt(p, L, y + i * 10.4, ln, 7.6, False, INK)
    y += 24
    for i, ln in enumerate(wrap(
            "后果：品名判空 → 个人消费品规则失效 → 8 张全部 accept（含会计判 reject 的内衣、儿童洗澡架）。"
            "修复后品名全对，8 张变 4 flag / 4 accept。", 7.5, CW)):
        txt(p, L, y + i * 10.0, ln, 7.5, False, RED)
    y += 20
    # 小表
    cw2 = [CW * 0.30, CW * 0.14, CW * 0.14, CW * 0.14, CW * 0.14, CW * 0.14]
    p.draw_rect(fitz.Rect(L, y, R, y + 15), color=None, fill=NAVY)
    xx = L
    for c, w in zip(["票面品名", "金额", "修复前", "修复后", "会计A", "会计B"], cw2):
        txt(p, xx + 5, y + 10.5, c, 7.0, True, WHITE)
        xx += w
    y += 15
    inv_rows = [
        ("小棉哚洗脸巾", "68.30", "accept", "flag", "flag", "flag"),
        ("儿童洗澡架", "179.00", "accept", "flag", "reject", "reject"),
    ]
    for i, r in enumerate(inv_rows):
        if i % 2 == 0:
            p.draw_rect(fitz.Rect(L, y, R, y + 14), color=None, fill=(0.995, 0.996, 0.998))
        xx = L
        for t, w, col in zip(r, cw2, [INK, INK, RED, GREEN, GREY, GREY]):
            txt(p, xx + 5, y + 10, t, 7.0, False, col)
            xx += w
        y += 12
    y += 10

    # ── 九、第三方定标
    txt(p, L, y, "九、请第三位会计对 56 条分歧票定标（终于有真值了）", 10, True, NAVY)
    y += 11
    _s9a = ("两位会计在 111 张里有 56 张判得不一致。请第三位会计独立定标：与 A 一致 55/56"
            "（Kappa 0.970），与 B 一致 1/56（Kappa −0.465）——分歧主要来自 B 与另两人的口径。")
    for i, ln in enumerate(wrap(_s9a, 7.5, CW)):
        txt(p, L, y + i * 9.8, ln, 7.5, False, INK)
    y += len(wrap(_s9a, 7.5, CW)) * 9.8 + 4
    _s9b = ("真值合并：A/B 一致的 55 张取 A 的结论，56 张分歧取 C 定标——111 张全覆盖。"
            "其中能唯一配到发票 PDF 的 42 张，才是对外该引用的总体口径。")
    for i, ln in enumerate(wrap(_s9b, 7.5, CW)):
        txt(p, L, y + i * 9.8, ln, 7.5, False, INK)
    y += len(wrap(_s9b, 7.5, CW)) * 9.8 + 3
    # 两口径对照表
    cw9 = [CW * 0.30, CW * 0.23, CW * 0.23, CW * 0.24]
    p.draw_rect(fitz.Rect(L, y, R, y + 14), color=None, fill=NAVY)
    xx = L
    for c, w in zip(["口径", "v3.7.8", "v3.8.0", "误放行 v3.8.0"], cw9):
        txt(p, xx + 5, y + 10, c, 7.0, True, WHITE)
        xx += w
    y += 14
    _r9 = [("42 张 · 全量真值（主口径）", "19.4%", "47.6–50.0%", "2.6–5.1%", GREEN),
           ("13 张 · 仅分歧票", "21.4%", "61.5–69.2%", "0–7.7%", GREY)]
    for i, (a, b, c, dv, col) in enumerate(_r9):
        if i % 2 == 0:
            p.draw_rect(fitz.Rect(L, y, R, y + 14), color=None, fill=(0.995, 0.996, 0.998))
        xx = L
        for t, w, cc, bold in ((a, cw9[0], INK, True), (b, cw9[1], GREY, False),
                               (c, cw9[2], col, True), (dv, cw9[3], col, True)):
            txt(p, xx + 5, y + 9.5, t, 7.0, bold, cc)
            xx += w
        y += 14
    y += 8
    _s9c = ("v3.8.0 改动：5 个税务分类入表 + 新增 SEM-NONBUSINESS（科目×品名）+ 食堂/工装豁免"
            " + 修印刷品抽取。42 张失配 21 条，其中 19 条是 reject→flag（判了转人工、没直接退），"
            "真正误放行 1–2 条，都在 5% 以内。")
    for i, ln in enumerate(wrap(_s9c, 7.5, CW)):
        txt(p, L, y + i * 9.8, ln, 7.5, False, INK)
    y += len(wrap(_s9c, 7.5, CW)) * 9.8 + 2
    _tail = "为什么报区间：完整票面 50.0%、脱敏样例 47.6%，42 张只差 RO040 一张（脱敏擦掉开票方）。两个都报，不挑。"
    for k, ln in enumerate(wrap(_tail, 6.9, CW)):
        txt(p, L, y + k * 9.2, ln, 6.9, False, GREY)
    # 页脚
    p.draw_line((L, H - 34), (R, H - 34), color=(0.87, 0.88, 0.91), width=0.6)
    txt(p, L, H - 22, "VoucherTutor · 真实票据双人盲标 · 2026-12-01", 6.6, False, GREY)
    txt(p, R - 24, H - 22, "P9", 6.6, True, NAVY, "right")

    d.subset_fonts()
    d.save(out, garbage=4, deflate=True)
    print("生成", out)


if __name__ == "__main__":
    main(sys.argv[1])
