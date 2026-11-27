# -*- coding: utf-8 -*-
"""证据强度评估 —— 让置信度反映**本票的证据**，而不是场景常数。

【为什么要做这件事】
外部连续两轮指出：置信度是场景常数（差旅恒 0.888 / 费用恒 0.888），
"等于没给信息量"。根因是置信度直接来自仲裁层的**归一化票分布**——
同一场景里各角色的权重与立场模式几乎恒定，票分布自然恒定，
于是"这张票有多确定"退化成了"这是哪一类票"。

真实的确定性应该来自**证据**：
  · 票面自己说了是什么业务（摘要/品名/OCR 里有可识别要素）→ 证据充分
  · 依据全部来自会计自己填的分录摘要 → 证据是自证的，不该给高置信
  · 规则是否真的判了、判了几条、是否有 OCR 原始件支撑 → 都是证据
  · OCR 信息不足、摘要是占位符/泛化词 → 证据弱，置信度必须下来

因此这里算一个**证据强度分**，再据此调整对外置信度：
    confidence = clamp(仲裁置信度 + (evidence_score - 0.5) * 调整幅度)

设计约束（重要）：
  1. **不改变判定**：证据分只调整"对外显示的置信度"，不参与仲裁计分、
     不参与硬规则判定，因此不会把准确率带偏；
  2. **不与决策自相矛盾**：调整后有下限保护（accept 不低于 0.62 等），
     不会出现"accept 却只有 0.4 置信"这种自相矛盾的展示；
  3. **完全确定**：纯函数，同一输入永远同一结果（可复现）。
"""

from __future__ import annotations

__all__ = ["evidence_profile", "adjust_confidence"]

# 票面侧字段（原始凭证/业务内容），与"用户自填"严格区分
_TICKET_FIELDS = ("票面摘要", "票面品名", "OCR原文", "文件名")

# 摘要"无语义"形态（与 core/semantic.py 的词表保持同一口径）
_PLACEHOLDER = {"", "x", "X", "无", "待补", "-", "—", "待定", "未知", "n/a",
                "N/A", "测试", "暂无", "／", "/"}
_VAGUE = {"费用", "其他", "往来", "款项", "支出", "开支"}
_PROCESS = {"报销", "支付", "付款", "转帐", "转账", "过账", "入账", "走账"}


def _is_nonsemantic(summary: str) -> bool:
    """摘要是否没有载明经济业务内容。"""
    s = (summary or "").strip()
    if not s:
        return True
    if s in _PLACEHOLDER or s in _VAGUE or s in _PROCESS:
        return True
    # 编号/短码（如 "ABC"、"01"、"A1"）
    if len(s) <= 3 and all(ch.isalnum() or ch in "-_#" for ch in s):
        return True
    return False


def evidence_profile(voucher=None, subject_rec=None, rule_hits=None,
                     ocr_insufficient=False, ocr_conf=None, llm_used=False):
    """计算本票的证据强度。

    返回 {"score": 0..1, "factors": [{"name","delta","note"}], "note": str}
    """
    voucher = voucher or {}
    subject_rec = subject_rec or {}
    factors = []
    score = 0.5

    def add(name, delta, note):
        nonlocal score
        score += delta
        factors.append({"name": name, "delta": round(delta, 3), "note": note})

    # ---- ① 票面业务要素（最强证据）----
    ticket_els, self_els = set(), set()
    for cand in ((subject_rec.get("candidates") or [])[:1]):
        ev = cand.get("evidence") or {}
        for it in (ev.get("element_sources") or []):
            el = it.get("element")
            fields = it.get("fields") or []
            if any(f in _TICKET_FIELDS for f in fields):
                ticket_els.add(el)
            else:
                self_els.add(el)
        if not ev.get("element_sources") and ev.get("elements"):
            # 兼容没有来源标注的老结构：只当作弱证据
            self_els.update(ev.get("elements") or [])
    # 重要：票面摘要为空时，系统会用**首条分录摘要**回填摘要字段
    # （会计自己写的），因此此时"票面摘要"里出现的要素**仍是自证**，
    # 不能算原始凭证证据。这里按 voucher 的真实摘要还原证据归属。
    _real_summary = str((voucher or {}).get("summary") or "").strip()
    _summary_real = bool(_real_summary) and not _is_nonsemantic(_real_summary)
    if not _summary_real and ticket_els:
        # 回填导致的"票面要素"实为会计自述，降级为自证证据
        self_els |= ticket_els
        ticket_els = set()
    if ticket_els:
        add("票面业务要素", 0.10 * min(len(ticket_els), 2),
            "票面（摘要/品名/OCR）识别出 %s，属原始凭证证据" % "、".join(sorted(ticket_els)))
    elif self_els:
        add("仅自填分录要素", -0.08,
            "要素只来自会计自填的分录摘要（%s），属自证证据"
            % "、".join(sorted(self_els)))

    # ---- ② 规则侧证据 ----
    hits = [h for h in (rule_hits or []) if not h.get("advisory")]
    hard = [h for h in hits if h.get("severity") in ("block", "high")]
    warn = [h for h in hits if h.get("severity") == "warn"]
    if hits:
        add("规则命中", 0.06,
            "命中 %d 条规则（%s）" % (len(hits),
                                     "、".join(str(h.get("rule_id")) for h in hits[:3])))
        if hard:
            add("高危规则", 0.04, "含 block/high 级规则，证据明确指向风险")
        elif len(hits) >= 3:
            add("多准则交叉", 0.03, "多条准则同时命中，非单点误判")
    else:
        add("无规则命中", -0.06, "没有任何准则命中，缺乏独立校验证据")

    # ---- ③ 摘要质量 ----
    summary = str(voucher.get("summary") or "")
    if _is_nonsemantic(summary):
        add("摘要无业务内容", -0.10,
            "票面摘要为占位/泛化/编号，未载明经济业务内容")
    elif not ticket_els:
        add("摘要要素未识别", -0.04, "摘要有内容但未能识别出业务要素")

    # ---- ④ OCR 证据 ----
    if ocr_insufficient:
        add("OCR 信息不足", -0.15, "票据识别要素不足，需人工确认")
    elif ocr_conf is not None:
        try:
            oc = float(ocr_conf)
            if oc < 0.70:
                add("OCR 置信偏低", -0.05, "票面识别置信度 %.2f，证据偏弱" % oc)
        except Exception:
            pass

    # ---- ⑤ 模型语义复核 ----
    if llm_used:
        add("语义复核", 0.05, "已调用真实模型做深度语义复核，结论有第二来源支撑")

    score = max(0.0, min(1.0, score))
    notes = "；".join(f["note"] for f in factors[:3])
    return {"score": round(score, 3), "factors": factors,
            "note": notes or "无附加证据说明",
            "ticket_elements": sorted(ticket_els),
            "self_reported_elements": sorted(self_els)}


def adjust_confidence(base_conf, decision, profile, amplitude=0.24):
    """用证据强度调整对外置信度（不改变判定）。

    返回 (adjusted_confidence, factors)
    """
    try:
        base = float(base_conf or 0)
    except Exception:
        base = 0.0
    delta = (float(profile.get("score") or 0.5) - 0.5) * amplitude
    out = base + delta
    # 下限保护：不让展示值与结论自相矛盾
    floor = {"accept": 0.62, "flag": 0.45, "reject": 0.70}.get(decision, 0.45)
    out = max(out, floor)
    out = min(out, 0.985)
    return round(out, 3), round(delta, 3)
