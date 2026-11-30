# -*- coding: utf-8 -*-
"""未知场景兜底：规则零命中 + 命中业务实质关键词 → 强制转人工。

## 为什么需要这一层

规则外盲测（docs/规则外测试-证据与边界.md）测出一个真问题：
60 条规则外样本里，场景名带明确违规信号的 22 条中，有 7 条被判 accept（误放行 32%）。
这 7 条全部集中在**业务实质类**：预付卡、代垫、预付款记成费用、分期首付记成费用。

根因不是规则写错了，而是现行 81 条规则**只用凭证字段复算**，
而「这笔预付卡该不该按费用处理」需要业务上下文，票面上没有。
既然这类形态规则覆盖不了，那就**不能悄无声息地放行**——放行等于默认它没问题。

## 设计边界（必须守住的三条）

1. **只在零命中时介入**。已有一条规则命中（不论 severity）时，本层完全不动，
   避免把「已有明确结论」的票改成更模糊的结论。
2. **只把 accept 改成 flag，不做其它改动**。reject 不变、flag 不变——
   兜底的作用是「不确定就别放行」，不是「不确定就拒绝」。
3. **不改已有规则的求值**。本层是判定汇合后的一道闸，不参与 SafeEval。

## 代价（实测，不是估算）

240 主集：受影响 2 条
  · E42「设备预付款」记管理费用 → accept 改为 flag（准确率 -1，240 → 239）
  · E140「上年多计费用的冲减」→ 原本已 reject，不受影响
60 条规则外样本：预计把 7 条误放行中的大部分转成 flag。

人工量代价估算见 tools/unknown_fallback_impact.py。

用法：
    from core.unknown_scene_fallback import apply as unknown_fallback
    decision, note = unknown_fallback(decision, voucher, rule_hits)
"""

# 12 类业务实质关键词。这些场景的判断需要票面之外的上下文
# （业务发生年度、资金性质、合同状态），现行规则无法可靠覆盖。
BUSINESS_KEYWORDS = (
    "预付卡", "充值", "押金", "保证金", "代垫", "垫付",
    "跨年", "上年", "去年", "预付", "购物卡", "礼品卡", "分期", "摊销",
)

# 命中的场景归类，用于在提示里说清「属于哪一类未覆盖形态」
SCENE_GROUPS = {
    "预付卡": ("预付卡", "充值", "购物卡", "礼品卡"),
    "押金保证金": ("押金", "保证金"),
    "代垫款": ("代垫", "垫付"),
    "跨年度费用": ("跨年", "上年", "去年"),
    "预付款": ("预付",),
    "分期摊销": ("分期", "摊销"),
}


def _text_of(voucher):
    """把凭证里所有可读文本拼起来（摘要 + 各分录摘要 + 科目）。"""
    if not isinstance(voucher, dict):
        return ""
    parts = [str(voucher.get("summary") or ""), str(voucher.get("subject") or "")]
    for ln in (voucher.get("lines") or []):
        if isinstance(ln, dict):
            parts.append(str(ln.get("summary") or ""))
            parts.append(str(ln.get("subject") or ""))
    return " ".join(parts)


def detect(voucher):
    """返回命中的场景组列表；空列表表示不属于已知的未覆盖形态。"""
    txt = _text_of(voucher)
    if not txt.strip():
        return []
    return [g for g, kws in SCENE_GROUPS.items() if any(k in txt for k in kws)]


def apply(decision, voucher, rule_hits):
    """兜底层主入口。

    返回 (decision, note)：
      decision —— 兜底后的结论（只可能在 accept → flag 时变化）
      note     —— 触发说明；未触发时为 None
    """
    if decision != "accept":
        return decision, None
    # 已有规则命中时不动（规则给了结论，就不该被兜底覆盖）
    if [h for h in (rule_hits or []) if h.get("severity") != "info"]:
        return decision, None
    groups = detect(voucher)
    if not groups:
        return decision, None
    note = (
        "规则未覆盖的形态（%s）：现行 81 条规则只用凭证字段复算，"
        "该类判断需要业务上下文（业务年度/资金性质/合同状态），规则无法可靠覆盖。"
        "为不误放行，转人工复核。" % "、".join(groups)
    )
    return "flag", note
