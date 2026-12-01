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

    txt(p, L, 40, "真实票据双人盲标：111 张，误放行 65.8% → 30.3%", 14, True, NAVY)
    txt(p, L, 56, "这是第一次用真人真票检验，不是自建集上的自测", 8.2, False, GREY)
    p.draw_line((L, 64), (R, 64), color=NAVY, width=1.2)

    y = 80
    # ── 一句话
    p.draw_rect(fitz.Rect(L, y, R, y + 46), color=WARM_BD, fill=WARM, radius=0.03)
    txt(p, L + 10, y + 17, "一句话", 8.4, True, (0x8A / 255, 0x5A / 255, 0))
    for i, ln in enumerate(wrap(
            "111 张真实票据、两名会计独立标注：双人一致性 Kappa 仅 0.2420，"
            "说明「该不该转人工」本身依赖经验；系统误放行 65.8%，补词表后降到 30.3%。", 8.2, CW - 20)):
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

    # ── 二、系统表现
    txt(p, L, y, "二、系统在这批票上的表现（两个口径都报）", 10, True, NAVY)
    y += 13
    cw = [CW * 0.28, CW * 0.18, CW * 0.18, CW * 0.18, CW * 0.18]
    p.draw_rect(fitz.Rect(L, y, R, y + 16), color=None, fill=NAVY)
    xx = L
    for c, w in zip(["对比口径", "准确率", "误放行", "误拒", "说明"], cw):
        txt(p, xx + 6, y + 11, c, 7.4, True, WHITE)
        xx += w
    y += 16
    rows = [
        ("改造前 · vs 会计 A", "45.0%", "65.8%", "0.0%", "词表未覆盖", RED),
        ("改造前 · vs 会计 B", "45.9%", "73.6%", "20.7%", "同上", RED),
        ("补词表后 · vs 会计 A", "56.8%", "30.3%", "0.0%", "-35.5pp", GREEN),
        ("补词表后 · vs 会计 B", "50.5%", "32.1%", "29.3%", "-41.5pp / 误拒升", GREEN),
    ]
    for i, (a, b, c, d2, note, col) in enumerate(rows):
        if i % 2 == 0:
            p.draw_rect(fitz.Rect(L, y, R, y + 15), color=None, fill=(0.995, 0.996, 0.998))
        xx = L
        for t, w, bold, cl in ((a, cw[0], True, INK), (b, cw[1], False, INK),
                               (c, cw[2], True, col), (d2, cw[3], False, INK),
                               (note, cw[4], False, GREY)):
            txt(p, xx + 6, y + 10.5, t, 7.2, bold, cl)
            xx += w
        y += 15
    y += 10

    # ── 三、50 条误放行拆解
    txt(p, L, y, "三、65.8% 里有多少是系统真错、多少是会计分歧", 10, True, NAVY)
    y += 13
    items = [
        ("21 条：系统真该拦", "两人都判 reject 或 flag", GREEN,
         "半身裙、吊带、唇蜜、连裤袜、婴幼儿酸奶、儿童吸管杯、护发素、洁面乳、洗衣液、被子、香薰机、鳕鱼……"),
        ("29 条：两人自己就分歧", "系统无论怎么判都错一边", ORANGE,
         "牛奶（A flag / B accept）、图书（A flag / B accept）、牙膏（A reject / B accept）、2 元打车"),
    ]
    for title, sub, col, ex in items:
        p.draw_rect(fitz.Rect(L, y, L + 4, y + 34), color=None, fill=col)
        txt(p, L + 10, y + 11, title, 8.4, True, col)
        txt(p, L + 10 + FB.text_length(title, fontsize=8.4) + 10, y + 11, sub, 7.4, False, GREY)
        for i, ln in enumerate(wrap(ex, 7.2, CW - 16)):
            txt(p, L + 10, y + 23 + i * 9.6, ln, 7.2, False, INK)
        y += 42
    y += 2

    # ── 四、做了什么
    txt(p, L, y, "四、补了什么（v3.7.5）", 10, True, NAVY)
    y += 13
    for i, ln in enumerate(wrap(
            "按这 21 条真实误放行扩充个人消费品品类表：新增「家纺日用」「食品保健」两类，"
            "扩充「母婴用品」「美妆护肤」「服装鞋帽」三类，共 40 余个品名词。"
            "词表里原有的工业语境豁免（如「传动皮带」不按个人皮带判）保持不变。", 7.6, CW)):
        txt(p, L, y + i * 10.4, ln, 7.6, False, INK)
    y += len(wrap("按这 21 条真实误放行扩充个人消费品品类表：新增「家纺日用」「食品保健」两类，"
                  "扩充「母婴用品」「美妆护肤」「服装鞋帽」三类，共 40 余个品名词。"
                  "词表里原有的工业语境豁免（如「传动皮带」不按个人皮带判）保持不变。", 7.6, CW)) * 10.4 + 10

    # ── 五、边界
    p.draw_rect(fitz.Rect(L, y, R, y + 62), color=(0.93, 0.80, 0.55), fill=WARM, radius=0.03)
    txt(p, L + 10, y + 15, "五、必须说清的三个边界", 7.8, True, (0x8A / 255, 0x5A / 255, 0))
    txt(p, L + 10, y + 29, "① 0.975 不能外推：那 240 题是围绕规则构造的；这批真实票据上准确率是 56.8%（A 口径）。两个分母不同，不可混用。", 7.2, False, INK)
    txt(p, L + 10, y + 41, "② 补词表压低了 A 口径误放行，却抬高了 B 口径误拒（29.3%）——系统只能选一边站，这是两人分歧的直接后果。", 7.2, False, INK)
    txt(p, L + 10, y + 53, "③ 剩余误放行主要是「需行程佐证」类（如 1080 元往返交通费），票面上没有行程字段，规则拿不到依据。", 7.2, False, INK)
    y += 62 + 14

    # ── 六、下一步
    txt(p, L, y, "六、下一步", 10, True, NAVY)
    y += 13
    for t, s in [("P1 争议仲裁", "29 条分歧交第三位会计定标准答案"),
                 ("P2 扩大样本", "征集至 200 张以上，当前单一单位占比高"),
                 ("P2 交通费", "补「行程佐证」规则，需票面增加车次字段")]:
        txt(p, L + 2, y, "·", 7.6, True, BLUE)
        txt(p, L + 10, y, t, 7.4, True, INK)
        txt(p, L + 78, y, s, 7.0, False, GREY)
        y += 11

    y += 10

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
        txt(p, L, y + i * 10.2, ln, 7.5, False, RED)
    y += 26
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
        ("拖鞋SLIPPER", "534.10", "accept", "flag", "flag", "reject"),
        ("服装*内衣", "278.00", "accept", "flag", "reject", "reject"),
    ]
    for i, r in enumerate(inv_rows):
        if i % 2 == 0:
            p.draw_rect(fitz.Rect(L, y, R, y + 14), color=None, fill=(0.995, 0.996, 0.998))
        xx = L
        for t, w, col in zip(r, cw2, [INK, INK, RED, GREEN, GREY, GREY]):
            txt(p, xx + 5, y + 10, t, 7.0, False, col)
            xx += w
        y += 14
    y += 12

    # ── 八、这个结果意味着什么
    txt(p, L, y, "八、这批数据对产品定位的修正", 10, True, NAVY)
    y += 14
    for title, body in [
        ("票面明确违规的，系统可靠", "服装、化妆品、婴幼儿用品这类品名，两位会计一致判 reject，补词表后系统全部拦住。"),
        ("边界判断的，系统不能替人做决定", "牛奶算不算福利、2 元打车要不要复核——两位会计自己都答不一致，应如实转人工。"),
    ]:
        txt(p, L + 2, y, "▍" + title, 7.6, True, BLUE)
        y += 10
        for ln in wrap(body, 7.0, CW - 12):
            txt(p, L + 12, y, ln, 7.0, False, INK)
            y += 9.2
        y += 4

    # 页脚
    p.draw_line((L, H - 34), (R, H - 34), color=(0.87, 0.88, 0.91), width=0.6)
    txt(p, L, H - 22, "VoucherTutor · 真实票据双人盲标 · 2026-12-01", 6.6, False, GREY)
    txt(p, R - 24, H - 22, "P9", 6.6, True, NAVY, "right")

    d.subset_fonts()
    d.save(out, garbage=4, deflate=True)
    print("生成", out)


if __name__ == "__main__":
    main(sys.argv[1])
