"""
core/nexent.py —— Nexent 决策层（修复硬伤四"权重仲裁过于简单"）。
不再是 if-else 加权投票，而是：
- 对每个候选决策/科目计算加权得分；
- 用候选分布的熵度量"不确定性"；
- 输出每个候选的置信度；
- 综合置信度低于拒识阈值 -> decision=reject（转人工），并给出不确定性来源。
"""
import math

import config


def _entropy(probs: list) -> float:
    s = sum(probs)
    if s <= 0:
        return 1.0
    p = [x / s for x in probs]
    return -sum(x * math.log(x + 1e-9) for x in p if x > 0)


def arbitrate(rule_hits: list, agent_votes: list, weights: dict) -> dict:
    """
    rule_hits: [{"severity","weight","rule_id"}]
    agent_votes: [{"agent","vote":"accept|flag|reject","confidence":0..1}]
    返回 {decision, candidates:[{label,confidence}], uncertainty, reason}
    """
    sev_w = {"block": 3.0, "high": 2.0, "warn": 1.0, "info": 0.3}
    # 1) 规则侧聚合：block/high 计入 reject，warn/info 计入 flag
    #    【advisory 命中不参与计分】MEM-SPLIT / MEM-REPEAT 来自"近 20 条判定"的
    #    滚动统计，属**顺序相关**信号：同一张票会因为"之前提交过什么"而改变结论
    #    （外部复核实测：同一张高铁票第一次 flag 0.669，插入 6 张无关票后再交
    #    变成 accept 0.831）。系统的立身之本是"确定性、可复现"，因此这类信号
    #    只作为给会计看的提示保留在命中列表与审计链里，不进入投票与仲裁计分。
    #    长期画像类（MEM-SUBJECT / MEM-AMOUNT）来自人工纠正记录，与提交顺序无关，
    #    仍然参与判定。
    _vote_hits = [h for h in (rule_hits or []) if not h.get("advisory")]
    reject_s = 0.0
    flag_s = 0.0
    for h in _vote_hits:
        w = sev_w.get(h.get("severity", "warn"), 1.0) * h.get("weight", 1.0)
        if h.get("severity") in ("block", "high"):
            reject_s += w
        else:
            flag_s += w
    # 2) agent 侧聚合
    aw = {"accept": 0.0, "flag": 0.0, "reject": 0.0}
    _advisory_accept_skipped = []
    _abstained = []
    for v in agent_votes:
        w = weights.get(v.get("agent"), 1.0) * v.get("confidence", 0.5)
        _vote = v.get("vote", "accept")
        # 【v3.10.6】程序票只收异议、不收同意。
        # 调用方（agents/orchestrator.py）会给"本环节无异常"的立场打 advisory 标记：
        # 安全检查没发现注入、要素抽取成功、勾稽一致、没发现舞弊、讲解已生成
        # —— 这些都不是"同意入账"的证据。旧实现把它们当 accept 票累加，
        # 导致职能角色越多、真违规越难被 flag（实测 flag 0.514 / accept 0.486）。
        # 任何否定性立场（block/reject/inconsistent/low-confidence）不带此标记，照常计入。
        # 弃权：与合规无关的立场（如"讲解由大模型生成"），两个方向都不算，
        # 连分母都不进。把它当 flag 会让正常票凭空背上反对票。
        if v.get("abstain"):
            _abstained.append(v.get("agent"))
            continue
        # 【v3.10.7】票型不在 accept/flag/reject 里的（含 vote_of 判定的
        # 弃权）一律不进分母。绝不能因为"没登记"就落到某个默认票上。
        if _vote not in aw:
            _abstained.append(v.get("agent"))
            continue
        if v.get("advisory") and _vote == "accept":
            _advisory_accept_skipped.append(v.get("agent"))
            continue
        aw[_vote] += w

    # 3) 合并 -> 候选分布
    accept = aw["accept"] + max(0.0, 1.0 - flag_s * 0.4)
    flag = aw["flag"] + flag_s
    reject = aw["reject"] + reject_s
    dist = [accept, flag, reject]
    labels = ["accept", "flag", "reject"]
    ent = _entropy(dist)
    total = sum(dist)
    norm = [d / total for d in dist]
    candidates = sorted(
        [{"label": l, "confidence": round(c, 3)} for l, c in zip(labels, norm)],
        key=lambda x: -x["confidence"])
    top = candidates[0]
    uncertainty = round(ent / math.log(3), 3)  # 归一化到 0..1

    # 4) 决策：硬性 block/high 规则强制拒识；有规则命中至少标记(flag)；
    #    综合置信度低于阈值亦拒识。
    hard_reject = any(h.get("severity") in ("block", "high") for h in _vote_hits)

    # 【v3.10.7b】"有几张票没进分母"要说在明处，且**每个分支都要说**。
    # 只在正常分支说、别的分支不说，等于让用户以为 accept=0.00 是"没人认可"。
    _skip = list(_advisory_accept_skipped) + list(_abstained)
    _skip_note = ("（另有 %d 张程序/弃权票未计入结论：%s）" % (
        len(_skip), "、".join(sorted(set(_skip))))) if _skip else ""
    if hard_reject:
        decision = "reject"
        reason = "存在 block/high 级规则命中，强制拒识/转人工"
    elif top["label"] == "reject":
        # 【v3.10.7b】多数票本身就是"不予通过"，**与阈值无关**。
        # 旧实现把这条与"低于阈值"并进一个 or 分支，于是输出
        #   "综合置信度 0.65 低于拒识阈值 0.50"
        # —— 一句话能被一眼推翻。理由说错，比不说更糟。
        decision = "reject"
        reason = ("加权仲裁：accept=%.2f flag=%.2f reject=%.2f，"
                  "共识落于 reject（占比 %.2f）" % (accept, flag, reject, top["confidence"]))
    elif top["confidence"] < config.REJECT_CONFIDENCE_THRESHOLD:
        decision = "reject"
        reason = ("结论置信度 %.2f 低于拒识阈值 %.2f（最高票也未过半，"
                  "分布过于分散，不强行下结论）"
                  % (top["confidence"], config.REJECT_CONFIDENCE_THRESHOLD))
    elif top["label"] == "accept" and any(h.get("severity") in ("warn", "high", "block") for h in _vote_hits):
        decision = "flag"
        reason = "加权仲裁落于 accept，但存在 warn/high 级规则命中，至少标记为需复核"
    else:
        decision = top["label"]
        reason = "加权仲裁：accept=%.2f flag=%.2f reject=%.2f，共识落于 %s" % (accept, flag, reject, top["label"])

    if _skip_note:
        reason += _skip_note

    return {
        "decision": decision,
        "candidates": candidates,
        "top_confidence": top["confidence"],
        "uncertainty": uncertainty,
        "reason": reason,
        # 【v3.10.6】留痕：哪些角色的"本环节无异常"没有计入结论分布。
        # 这不是隐藏信息——前端计票表会逐行标注，这里只是让机器也能读。
        "advisory_accept_skipped": _advisory_accept_skipped,
        "abstained": _abstained,
    }
