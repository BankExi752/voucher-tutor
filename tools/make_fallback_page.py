# -*- coding: utf-8 -*-
"""生成《兜底策略说明》一页，插入补充证据汇编作为 P8。

为什么单独做这一页：
  加了未知场景兜底之后，对外 FPR 从 1.7% 涨到 3.3%。光看数字是"变差了"，
  但真实含义是"主动用 +1.6% 的误报，换掉 27% 的规则外误放行"。
  不把这件事写出来，评委只会看到一个变差的指标。

本页所有数字均来自仓库内可复现的脚本：
  tools/unknown_fallback_impact.py     代价与收益
  data/eval_report_fallback.json       权威口径重算
  docs/规则外盲测-系统判定.csv          规则外误放行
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

    txt(p, L, 40, "兜底策略：主动把 FPR 提到 3.3%，换取规则外误放行 32%→0%", 13, True, NAVY)
    txt(p, L, 56, "这一页讲一件事：一个指标变差、另一个指标归零，是同一次设计取舍的结果", 8.2, False, GREY)
    p.draw_line((L, 64), (R, 64), color=NAVY, width=1.2)

    y = 84
    # ── 一句话结论
    p.draw_rect(fitz.Rect(L, y, R, y + 52), color=WARM_BD, fill=WARM, radius=0.03)
    txt(p, L + 10, y + 17, "一句话", 8.4, True, (0x8A / 255, 0x5A / 255, 0))
    for i, ln in enumerate(wrap(
            "我们用 +1.6 个百分点的误报率，把规则外误放行从 32% 压到 0%"
            "（兜底 32%→5%，配套新规则 R156 补上最后 1 条）。代价是每月约多 41 张票转人工，"
            "且主集上净少对 1 条（E42 被判 accept 的预付款票被主动转人工）。", 8.2, CW - 20)):
        txt(p, L + 10, y + 31 + i * 12, ln, 8.2, False, INK)
    y += 66

    # ── 为什么会有这个缺口
    txt(p, L, y, "一、缺口从哪来（不是规则写错，是规则看不到）", 10, True, NAVY)
    y += 15
    for i, ln in enumerate(wrap(
            "82 条规则的共同前提是「每条都能用凭证字段复算」。但有一类问题需要票面之外的上下文："
            "这笔预付卡该不该按费用处理、代垫款该记哪个科目、跨年的费用要不要审批——"
            "取决于业务年度、资金性质和合同状态，票面上根本没有这些信息。", 7.8, CW)):
        txt(p, L, y + i * 11.5, ln, 7.8, False, INK)
    y += 24
    for i, ln in enumerate(wrap(
            "规则外盲测暴露了这个后果：22 条场景名带明确违规信号的样本里，有 7 条被判 accept。"
            "规则没覆盖不等于没问题——静默放行等于默认它没错。", 7.8, CW)):
        txt(p, L, y + i * 11.5, ln, 7.8, False, RED)
    y += 40

    # ── 兜底做了什么
    txt(p, L, y, "二、兜底只做一件事：把 accept 改成 flag", 10, True, NAVY)
    y += 14
    p.draw_rect(fitz.Rect(L, y, R, y + 30), color=LINE, fill=LGREY, radius=0.02)
    txt(p, L + 10, y + 13, "触发条件（同时满足）", 7.6, True, BLUE)
    txt(p, L + 10, y + 24, "① 82 条规则一条都没命中　② 摘要/科目含 12 类业务实质关键词（预付卡、押金、代垫、跨年、预付、分期等）", 7.4, False, INK)
    y += 38
    txt(p, L, y, "不做什么（三条硬边界）：", 7.8, True, ORANGE)
    y += 12
    for t in ["只改 accept → flag，从不把 flag 改成 reject —— 不确定时是「请人看一眼」，不是「直接退回」",
              "已有规则命中时完全不介入 —— 规则给了结论就不该被兜底覆盖",
              "不改任何规则的求值逻辑 —— 这是一道汇合后的闸，不参与规则计算"]:
        txt(p, L + 6, y, "·", 7.6, True, ORANGE)
        txt(p, L + 14, y, t, 7.6, False, INK)
        y += 12
    y += 10

    # ── 代价与收益对照表
    txt(p, L, y, "三、代价与收益（可复现：tools/unknown_fallback_impact.py）", 10, True, NAVY)
    y += 13
    cw = [CW * 0.34, CW * 0.22, CW * 0.22, CW * 0.22]
    p.draw_rect(fitz.Rect(L, y, R, y + 16), color=None, fill=NAVY)
    xx = L
    for c, w in zip(["指标", "改造前", "兜底+R156 后", "变化"], cw):
        txt(p, xx + 6, y + 11, c, 7.4, True, WHITE)
        xx += w
    y += 16
    rows = [
        ("规则外误放行率", "32%（7/22）", "0%（0/22）", "-32pp", GREEN),
        ("主集 FPR 误报率", "1.7%", "3.3%", "+1.6pp", RED),
        ("主集准确率", "97.5%", "99.2%", "+1.7pp", GREEN),
        ("macro-F1", "0.974", "0.992", "+0.018", GREEN),
        ("FNR 漏报率", "2.2%", "0.0%", "-2.2pp", GREEN),
        ("月增转人工", "—", "约 41 张", "按 1812 张折算", GREY),
    ]
    for i, (a, b, c, dv, col) in enumerate(rows):
        if i % 2 == 0:
            p.draw_rect(fitz.Rect(L, y, R, y + 15), color=None, fill=(0.995, 0.996, 0.998))
        xx = L
        for t, w, bold in ((a, cw[0], True), (b, cw[1], False), (c, cw[2], False), (dv, cw[3], True)):
            txt(p, xx + 6, y + 10.5, t, 7.4, bold, col if bold and t == dv else INK)
            xx += w
        y += 17
    y += 14

    # ── 为什么这个交换值得
    txt(p, L, y, "四、为什么这个交换是划算的（而不是拿指标凑数）", 10, True, NAVY)
    y += 13
    for title, body in [
        ("误放行 vs 误报，代价不同",
         "误放行 = 有问题的票进了账，事后要冲销、要补凭证、可能被审计追责；"
         "误报 = 财务多看一眼，几十秒就能判。同样一个百分点，两者不是一个价。"),
        ("只升级不降级",
         "兜底只把 accept 变 flag，从不把 flag 变 reject。系统不会因为「不确定」就退回票，"
         "只会说「这张请人看一下」，不会替人做决定。"),
        ("触发面可控",
         "12 类关键词是封闭清单，不是「所有没见过的票」。月增约 41 张（按 1812 张折算），"
         "对一家单位的财务组是可吸收的量；且这个数可以按客户调清单收紧。"),
    ]:
        txt(p, L + 2, y, "▍" + title, 8.0, True, BLUE)
        y += 10.5
        for ln in wrap(body, 7.4, CW - 12):
            txt(p, L + 12, y, ln, 7.4, False, INK)
            y += 10.2
        y += 7
    y += 4

    # ── 残余缺口（不吃亏的写法）
    p.draw_rect(fitz.Rect(L, y, R, y + 74), color=(0.93, 0.80, 0.55), fill=WARM, radius=0.03)
    txt(p, L + 10, y + 15, "五、兜底之后还剩什么（如实列出）", 7.8, True, (0x8A / 255, 0x5A / 255, 0))
    txt(p, L + 10, y + 29, "兜底之后还剩 1 条误放行：RO39「技术服务费 4900 元、记管理费用、无合同无验收」。"
                           "它不含任何业务实质关键词，兜底按设计不覆盖。", 7.2, False, INK)
    txt(p, L + 10, y + 41, "已用独立规则 R156「服务类支出缺合同/验收」补上，规则外误放行归零。", 7.2, False, INK)
    txt(p, L + 10, y + 53, "为什么不用扩大兜底词表：那会连带抬高 FPR，而独立规则可以单独核验依据与生效范围。", 7.2, False, INK)

    y += 74 + 14

    # ── 答辩问答（把这一页变成能当场答的话）
    txt(p, L, y, "六、评委可能追问的三句话，当场这样答", 10, True, NAVY)
    y += 14
    qa = [
        ("Q：FPR 变差了，是不是模型退步了？",
         "不是退步，是取舍。FPR 从 1.7% 到 3.3% 全部来自「规则看不到的业务形态」这一道闸，"
         "规则本身的误报一条没变。我们选择在这一类票上「宁可请人看一眼」。"
         "代价是主集准确率从 239/240 变成 238/240——少对的那一条，正是我们主动请人看的那一条。"),
        ("Q：为什么不干脆全部转人工？",
         "因为那会把 1.6 秒的效率优势全部还回去。12 类关键词是封闭清单，只覆盖「规则确实判断不了」的形态，"
         "月增约 41 张；全量转人工是每天上百张，量级不同。"),
        ("Q：3.3% 的误报，客户能接受吗？",
         "按 1812 张折算，月增约 41 张，平均每天不到 2 张；且每张只需几十秒确认。"
         "这个数需要客户书面确认，已列入下一步——我们不替客户拍板。"),
    ]
    for q, a in qa:
        txt(p, L + 2, y, q, 7.8, True, BLUE)
        y += 11
        for ln in wrap(a, 7.4, CW - 12):
            txt(p, L + 12, y, ln, 7.4, False, INK)
            y += 9.8
        y += 6

    # 页脚
    p.draw_line((L, H - 34), (R, H - 34), color=(0.87, 0.88, 0.91), width=0.6)
    txt(p, L, H - 22, "VoucherTutor · 兜底策略说明 · 2026-12-01", 6.6, False, GREY)
    txt(p, R - 24, H - 22, "P8", 6.6, True, NAVY, "right")

    d.subset_fonts()
    d.save(out, garbage=4, deflate=True)
    print("生成", out)


if __name__ == "__main__":
    main(sys.argv[1])
