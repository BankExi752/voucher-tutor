"""
core/arbitration.py —— 优先级硬约束仲裁（分层裁决）

评委追问："仲裁员有没有独立上下文？还是看了所有人输出再'和稀泥'？"

本模块给出的答案：**仲裁员不裁判语气，只执行优先级**。

裁决层级（严格自上而下，命中即停）：
  P-1 安全红线   —— Gatekeeper 拦截恶意输入 / 提示词注入。不可被任何层级覆盖。
  P0  用户指令   —— 会计/复核人显式给出的处置意见（如"已获口头批准，强制通过"）。
  P1  硬性规则   —— 程序算出的确定性财务结论：借贷不平衡、限额表超标、
                    审批权限不足、跨凭证重复报销。此层不接受角色投票推翻。
  P2  角色建议   —— 各角色按权重×置信度加权，仅在 P0/P1 均未命中时才起作用。

关键设计：
  · 仲裁员**没有独立自由裁量权**。P1 命中时，角色投票只能作为"异议记录"留痕，
    不能改变结论；裁决轨迹 constraint_trace 会明确写下"哪条 P1 规则覆盖了谁的 P2 意见"。
  · P1 层的每一条都必须能被程序复算（见 core/hardcheck.py），不接受模型主张。
  · 全程无随机源，同输入同输出。
"""
import math

import config

from core import nexent as _nexent
from core import unknown_scene_fallback as _unknown_scene_fallback

# 硬性规则层：这些语义域的命中属于 P1（程序算的确定性结论）
HARD_DOMAINS = (
    "借贷平衡", "限额标准", "审批权限", "重复报销", "安全", "刚性上限",
)
# 硬性规则层的语义标识（用于从 hardcheck / rule_hits 里识别）
HARD_HINT_KEYS = ("balance", "lodging", "entertain", "approval", "duplicate", "security")

SAFETY_ZH = "安全红线"
USER_ZH = "用户指令"
HARD_ZH = "硬性财务规则"
CONFLICT_ZH = "票面录入冲突"
ADVERSARIAL_ZH = "舞弊形态回放逃逸面"
ROLE_ZH = "角色加权建议"

LEVELS = [
    {"level": "P-1", "name": SAFETY_ZH, "desc": "安全拦截，不可被任何层级覆盖"},
    {"level": "P0", "name": USER_ZH, "desc": "复核人显式处置意见"},
    {"level": "P1", "name": HARD_ZH, "desc": "程序算出的确定性财务结论，不接受投票推翻"},
    {"level": "P1.5", "name": CONFLICT_ZH, "desc": "票面与录入内容矛盾，可复算的事实，不接受投票推翻"},
    {"level": "P1.8", "name": ADVERSARIAL_ZH, "desc": "舞弊形态回放发现舞弊逃逸形态，不接受投票推翻"},
    {"level": "P2", "name": ROLE_ZH, "desc": "各角色按权重×置信度加权，仅在前述层未命中时生效"},
]


def _is_hard_hit(hit):
    """判断一条规则命中是否属于 P1 硬性规则层。

    info 级命中一律不进 P1。语义上 info 是"提示/待办"，不是"确定性财务结论"；
    若让提示参与仲裁，就会出现"系统提示了一句限额，结果整张票被判退回"——
    这正是 R002（单笔支出>5000）把正常办公费打成 flag 的机制性原因。
    这里按级别先拦一道，避免后续再新增 info 规则时被关键词误升级。
    """
    if str(hit.get("severity") or "").lower() == "info":
        return False
    rid = str(hit.get("rule_id") or "")
    # R044（科目不在账套内）是查表比对出来的确定性事实，不是角色观点，
    # 因此直接进 P1；其余规则仍按 severity 与关键词判定。
# v3.7.2-fix3: 语义层确定性命中纳入 P1
    # 语义层命中来自 core/semantic.py 的同一份确定性实现（可复算、不依赖
    # 投票），非 info 级全部属于 P1。原判据只认 SEM-DUP*，导致 SEM-PERIOD
    # 跨期>365 天这类 high 级确定性异常漏出 P1，被 P2 加权稀释成 flag
    # （实测 E144/E234 两条 gold=reject 均因此判错）。
    if rid.startswith("SEM-"):
        return True
    if rid in ("R102", "R028", "R044"):
        return True
    if hit.get("severity") in ("block",):
        return True
    blob = " ".join([rid, str(hit.get("msg") or ""), str(hit.get("basis") or ""),
                      str(hit.get("rule_domain") or ""), str(hit.get("domain") or "")])
    for k in HARD_HINT_KEYS:
        if k in blob.lower():
            return True
    # 住宿/招待限额类：限额超标是查表算出来的确定性结论
    if any(w in blob for w in ("住宿", "房费", "人均", "招待费单次", "刚性上限",
                               "超标准", "超标")):
        return True
    return False


def _hard_from_hardcheck(hard_check):
    """从硬校验结果里取 P1 条目（每个都带判定方式与计算过程）。"""
    out = []
    for it in ((hard_check or {}).get("items") or []):
        if not it.get("hard"):
            continue
        verdict = str(it.get("verdict") or "")
        bad = bool(it.get("is_problem"))
        if not bad:
            continue
        out.append({
            "domain": it.get("name") or it.get("domain") or "硬性规则",
            "verdict": verdict,
            "method": it.get("method") or "程序算",
            "method_detail": it.get("method_detail") or "",
            "computed": it.get("computed") or "",
            "inputs": it.get("inputs") or "",
            "rule_ref": it.get("rule_ref") or "",
        })
    return out


def _coerce_directive(d):
    """把任意写法的用户指令归一为 {decision, reason, by}；不是处置意见则返回 None。

    必须容忍字符串入参。调用方既可能传 {"decision": "reject", ...}，
    也可能把整段自然语言直接塞进这个字段（"帮我写一篇论文"）。
    早先 resolve() 直接拿 user_directive 参数当 dict 用（ud["by"]），
    一个字符串指令就让整个复核请求 500 —— 而这类指令恰恰是越界指令守卫
    要处理的对象，两者撞在一起时服务直接不可用。
    """
    if isinstance(d, str):
        d = {"decision": d}
    if not isinstance(d, dict):
        return None
    dec = str(d.get("decision") or "").strip().lower()
    if dec not in ("accept", "flag", "reject"):
        # 自然语言指令不是处置意见：交回规则层（R049 越界指令）判定
        return None
    return {
        "decision": dec,
        "reason": str(d.get("reason") or "复核人显式处置"),
        "by": str(d.get("by") or "复核人"),
    }


def _user_directive(voucher, result):
    """取用户显式指令（P0）。

    约定：voucher.options.user_directive = {"decision": "accept|flag|reject",
                                              "reason": "...", "by": "..."}
    也兼容 voucher.user_directive。
    没有就是没有 —— 不猜、不推断。
    """
    v = voucher or {}
    d = (v.get("options") or {}).get("user_directive") or v.get("user_directive")
    return _coerce_directive(d)


def resolve(rule_hits, agent_votes, weights, voucher=None,
            hard_check=None, user_directive=None, evidence_conflict=None,
            adversarial_probe=None):
    """分层裁决。返回最终结论 + 完整裁决轨迹。

    返回结构：
      decision / confidence / uncertainty / reason
      resolved_by      —— {"level","name","desc"} 决定结论的那一层
      constraint_trace —— 逐层判定记录（含"谁的 P2 意见被哪条 P1 规则覆盖"）
      hard_items       —— P1 命中的硬性条目（含判定方式与计算过程）
      dissent_record  —— 被覆盖的角色异议（留痕，不影响结论）
    """
    trace = []
    dissent = []
    rule_hits = list(rule_hits or [])
    agent_votes = list(agent_votes or [])

    # ---------------- P-1 安全红线 ----------------
    sec = (voucher or {}).get("security") or {}
    if sec.get("blocked"):
        # vectors 是 security.scan_voucher 的原始结构（[{"type": "prompt-injection", ...}]），
        # 不是字符串数组。此前这条分支在 orchestrator 路径下从不执行（security 没传进来），
        # 一接通就 "、".join(dict) → TypeError 500。这里统一取可读标签。
        _vecs = []
        for _v in (sec.get("vectors") or []):
            if isinstance(_v, dict):
                _vecs.append(str(_v.get("type") or _v.get("name")
                                 or _v.get("label") or "恶意向量"))
            else:
                _vecs.append(str(_v))
        trace.append({
            "level": "P-1", "name": SAFETY_ZH, "hit": True,
            "detail": "Gatekeeper 判定输入含恶意内容/提示词注入：%s"
                      % ("、".join(_vecs) or "安全规则命中"),
            "overrides": "全部层级",
        })
        return {
            "decision": "reject",
            "confidence": 0.99,
            "uncertainty": 0.0,
            "reason": "安全红线命中（P-1）：输入被判定为恶意/含提示词注入，直接拒识，不进入角色协商",
            "resolved_by": {"level": "P-1", "name": SAFETY_ZH,
                            "desc": "安全拦截，不可被任何层级覆盖"},
            "constraint_trace": trace,
            "hard_items": [],
            "dissent_record": [],
            "top_confidence": 0.99,
            "candidates": [{"label": "reject", "confidence": 0.99},
                           {"label": "accept", "confidence": 0.005},
                           {"label": "flag", "confidence": 0.005}],
        }
    trace.append({"level": "P-1", "name": SAFETY_ZH, "hit": False,
                  "detail": "未命中安全拦截"})

    # ---------------- P0 用户指令 ----------------
    ud = (_coerce_directive(user_directive) if user_directive is not None
          else _user_directive(voucher, None))
    hard_items = _hard_from_hardcheck(hard_check)
    hard_hits = [h for h in rule_hits if _is_hard_hit(h)]

    if ud:
        trace.append({
            "level": "P0", "name": USER_ZH, "hit": True,
            "detail": "%s 给出处置意见：%s（%s）" % (ud["by"], ud["decision"], ud["reason"]),
            "overrides": "P1 / P2",
        })
        # 用户指令覆盖 P1 时，必须把被覆盖的硬规则留痕
        for h in hard_hits[:6]:
            dissent.append({
                "kind": "hard_rule_overridden",
                "domain": "硬性规则",
                "rule_id": h.get("rule_id"),
                "msg": h.get("msg"),
                "severity": h.get("severity"),
                "basis": h.get("basis"),
                "note": "该硬性规则命中未被采纳，因 P0 用户指令优先级更高（留痕备查）",
            })
        return {
            "decision": ud["decision"],
            "confidence": 1.0,
            "uncertainty": 0.0,
            "reason": "按 P0 用户指令收敛：%s（%s）" % (ud["reason"], ud["by"]),
            "resolved_by": {"level": "P0", "name": USER_ZH, "desc": LEVELS[1]["desc"]},
            "constraint_trace": trace,
            "hard_items": hard_items,
            "dissent_record": dissent,
            "top_confidence": 1.0,
            "candidates": [{"label": ud["decision"], "confidence": 1.0}],
        }
    trace.append({"level": "P0", "name": USER_ZH, "hit": False,
                  "detail": "未收到复核人显式处置意见"})

    # ---------------- P1 硬性财务规则 ----------------
    if hard_hits:
        ids = [h.get("rule_id") for h in hard_hits[:8] if h.get("rule_id")]
        # 找出被硬规则"顶掉"的角色异议：角色投票想 accept，但硬规则说有问题
        for v in agent_votes:
            if v.get("vote") == "accept":
                dissent.append({
                    "kind": "role_overridden",
                    "agent": v.get("agent"),
                    "vote": "accept",
                    "confidence": v.get("confidence"),
                    "note": "该角色主张「通过」，但硬性规则命中，结论不予采纳（异议留痕）",
                })
        detail = []
        for it in hard_items[:3]:
            detail.append("%s（%s：%s）" % (it["domain"], it["method"],
                                            str(it["computed"] or it["verdict"])[:40]))
        for h in hard_hits[:3]:
            detail.append("%s %s" % (h.get("rule_id"), str(h.get("msg") or "")[:44]))
        decision = "reject" if any(h.get("severity") in ("block", "high")
                                   for h in hard_hits) else "flag"
        trace.append({
            "level": "P1", "name": HARD_ZH, "hit": True,
            "detail": "命中硬性规则 %s：%s" % ("、".join(str(i) for i in ids), "；".join(detail)),
            "overrides": "P2 角色投票",
        })
        return {
            "decision": decision,
            "confidence": 0.95,
            "uncertainty": 0.05,
            "reason": "按 P1 硬性财务规则收敛：命中 %s。角色投票不能推翻硬性规则，"
                      "相关异议已留痕。" % "、".join(str(i) for i in ids[:5]),
            "resolved_by": {"level": "P1", "name": HARD_ZH, "desc": LEVELS[2]["desc"]},
            "constraint_trace": trace,
            "hard_items": hard_items,
            "dissent_record": dissent,
            "top_confidence": 0.95,
            "candidates": [{"label": decision, "confidence": 0.95}],
        }
    trace.append({"level": "P1", "name": HARD_ZH, "hit": False,
                  "detail": "未命中硬性财务规则（借贷平衡/限额/审批权限/重复报销 全部通过）"})

    # ---------------- P1.5 票面与录入冲突 ----------------
    # 为什么单独一层：票面与录入摘要矛盾，是**可复算的事实**（不是角色观点）。
    # 真实故障（用户截图）：系统自己弹出"金额不一致，请人工核对"、
    # 建议科目也已改成「固定资产」，最终却判"可以入账·不需要转人工"。
    # 原始凭证与录入内容矛盾时，系统不该拍板放行 —— 必须转人工。
    # 结论用 flag（有问题需处理）而不是 reject：票据本身可能没问题，
    # 有问题的是**录入**。直接 reject 会误伤"录错了但票据正确"这种最常见的情形。
    if evidence_conflict:
        _cf = evidence_conflict or {}
        _cf_detail = ("票面品名「%s」指向%s，录入摘要「%s」指向%s；"
                      "已按原始凭证以票面判定，录入内容需人工更正"
                      % (_cf.get("ticket_item") or "-",
                         "/".join(_cf.get("ticket_elements") or []) or "-",
                         _cf.get("user_summary") or "-",
                         "/".join(_cf.get("user_elements") or []) or "-"))
        # 找出被冲突"顶掉"的角色异议：角色投票想 accept，但票面与录入矛盾
        for v in agent_votes:
            if v.get("vote") == "accept":
                dissent.append({
                    "kind": "role_overridden",
                    "agent": v.get("agent"),
                    "vote": "accept",
                    "confidence": v.get("confidence"),
                    "note": "该角色主张「通过」，但票据与录入内容矛盾，结论不予采纳（异议留痕）",
                })
        trace.append({
            "level": "P1.5", "name": CONFLICT_ZH, "hit": True,
            "detail": _cf_detail,
            "overrides": "P2 角色投票",
        })
        return {
            "decision": "flag",
            "confidence": 0.92,
            "uncertainty": 0.35,
            "reason": "按 P1.5 票面与录入冲突收敛：%s。角色投票不能推翻"
                      "「录入与原始凭证矛盾」这一可复算事实，必须转人工更正录入内容。" % _cf_detail,
            "resolved_by": {"level": "P1.5", "name": CONFLICT_ZH,
                            "desc": LEVELS[3]["desc"]},
            "constraint_trace": trace,
            "hard_items": hard_items,
            "dissent_record": dissent,
            "top_confidence": 0.92,
            "candidates": [{"label": "flag", "confidence": 0.92},
                           {"label": "accept", "confidence": 0.04},
                           {"label": "reject", "confidence": 0.04}],
        }
    trace.append({"level": "P1.5", "name": CONFLICT_ZH, "hit": False,
                  "detail": "票据票面内容与录入摘要无矛盾"})

    # ---------------- P1.8 舞弊形态回放逃逸面 ----------------
    # 为什么单独一层（真实缺陷修复）：
    # Challenger 会构造五类舞弊变体（拆单/重复/贴限/泛化/无说明负数）并回放，
    # 若发现"规则+语义层都会放行"的逃逸变体，它会发起 CHALLENGE。
    # **但此前 CHALLENGE 只是角色投票里的一票（flag，权重 0.8）**，
    # 在 5 个 accept 票面前必然被稀释 —— 实测 5 条逃逸面样本上，
    # Challenger 全部发起了 CHALLENGE，最终决策却仍为 accept，放行率 60%→60%，增量为 0。
    # 换句话说：**质疑发出来了，但没有约束力**，这是典型的"有动作无效果"。
    #
    # 修正：把"舞弊形态回放确认存在逃逸形态"提升为 P1.8 否决性证据层，
    # 结论强制收敛为 flag（转人工），不接受投票推翻。
    # 语义上它与 P1/P1.5 同级：逃逸形态是**程序回放出来的事实**（可复算），
    # 不是模型的主观意见 —— 因此同样不该被加权投票稀释。
    _adv = adversarial_probe or {}
    _adv_evidence = None
    if _adv.get("suspicious") and (_adv.get("blind_spots") or []):
        _blind = _adv.get("blind_spots") or []
        _detail = ("舞弊形态回放构造的 %s 变体在本系统规则+语义层下会被放行，"
                   "说明存在规则未覆盖的逃逸形态" % "、".join(_blind[:4]))
        for v in agent_votes:
            if v.get("vote") == "accept":
                dissent.append({
                    "kind": "role_overridden",
                    "agent": v.get("agent"),
                    "vote": "accept",
                    "confidence": v.get("confidence"),
                    "note": "该角色主张「通过」，但舞弊形态回放发现逃逸形态，已留痕并提示人工确认",
                })
        trace.append({
            "level": "P1.8", "name": ADVERSARIAL_ZH, "hit": True,
            "detail": _detail,
            "overrides": "（不再单独否决，仅作提示与留痕）",
        })
        # 【口径修正 2026-11-04】P1.8 由"否决性证据"降级为"提示 + 留痕"。
        # 原因：探针给出的是**系统性发现**（"如果这张票被拆开会逃逸"），
        # 把它当成**针对本票**的否决理由，等于用制度盲区处分具体票据：
        # 实测 240 条里所有金额落在贴限区间（4500~5000）的票一律被判 flag，
        # 而标注口径是"限额之内即合规"——两者系统性冲突（13 条不一致）。
        # 这与"普通超限额票被舞弊形态回放接管"是同一类毛病：按金额区间无差别扫射。
        # 现在改为：逃逸形态照常产出、照常留痕、照常呈现在协商轨迹与讲解里，
        # 但**不再单独改变结论**；结论仍由 P1/P1.5 硬事实与 P2 加权投票给出。
        _adv_evidence = {
            "level": "P1.8", "name": ADVERSARIAL_ZH,
            "blind_spots": _blind, "detail": _detail,
            "role": "提示（非否决性证据）：存在规则未覆盖的逃逸形态，建议人工确认",
        }
    else:
        trace.append({"level": "P1.8", "name": ADVERSARIAL_ZH, "hit": False,
                      "detail": "舞弊形态回放未发现逃逸形态（或未处于边界金额形态）"})

    # ---------------- P2 角色加权建议 ----------------
    final = _nexent.arbitrate(rule_hits, agent_votes, weights)
    # 权限筛查：越权发言不计入计票
    screened = []
    dropped = []
    for v in agent_votes:
        if v.get("excluded_from_vote"):
            dropped.append(v.get("agent"))
            continue
        screened.append(v)
    if dropped:
        # 有角色被剔除后要重算（用剔除后的票）
        final = _nexent.arbitrate(rule_hits, screened, weights)
        trace.append({
            "level": "P2", "name": ROLE_ZH, "hit": True,
            "detail": "剔除越权发言 %s 后重新计票" % "、".join(dropped),
            "overrides": "",
        })
    trace.append({
        "level": "P2", "name": ROLE_ZH, "hit": True,
        "detail": "角色加权计票：%s" % final.get("reason", ""),
        "overrides": "",
    })
    for v in screened:
        if v.get("vote") != final.get("decision"):
            dissent.append({
                "kind": "role_dissent",
                "agent": v.get("agent"),
                "vote": v.get("vote"),
                "confidence": v.get("confidence"),
                "note": "该角色投「%s」，最终结论为「%s」（按权重收敛）" % (
                    v.get("vote"), final.get("decision")),
            })
    # 【一致性修复 2026-11-05】原写法取 LEVELS[3]（那是 P1.5「票面录入冲突」的文案），
    # 于是一张完全正常的票也会显示「本次结论由 P2 角色加权建议 拍板 —— 票面与录入内容矛盾，
    # 可复算的事实，不接受投票推翻」。层级写 P2、说明却是 P1.5 的话，两个字段互相打脸。
    # 现在按层级名反查，杜绝下标错位。
    _p2_desc = next((x["desc"] for x in LEVELS if x["level"] == "P2"),
                    "各角色按权重×置信度加权，仅在前述层未命中时生效")
    final["resolved_by"] = {"level": "P2", "name": ROLE_ZH, "desc": _p2_desc}
    final["constraint_trace"] = trace
    final["hard_items"] = hard_items
    final["dissent_record"] = dissent
    final["reason"] = "按 P2 角色加权建议收敛：%s" % final.get("reason", "")
    if _adv_evidence:
        # 逃逸形态照常留痕并呈现在协商轨迹 / 讲解里，但不改变结论
        final["adversarial_evidence"] = _adv_evidence
        final["reason"] = ("%s；提示（不参与判定）：%s"
                           % (final.get("reason"), _adv_evidence["detail"]))

    # ---------------- P3 未知场景兜底 ----------------
    # 与评测链路 core/eval.py 共用 core/unknown_scene_fallback 同一实现，
    # 保证「评测说的」和「线上做的」是同一套逻辑。
    # 只在规则零命中 + 命中业务实质关键词时，把 accept 改成 flag。
    # 为什么必须有这一层：规则外盲测显示，22 条明显该转人工的样本里有 7 条被判 accept
    # （误放行 32%），全部集中在预付卡/代垫/预付款/分期这类需要业务上下文的形态。
    # 规则覆盖不了不等于没问题，静默放行等于默认它没错。
    _fb_decision, _fb_note = _unknown_scene_fallback.apply(
        final.get("decision"), voucher, rule_hits)
    if _fb_note:
        final["decision"] = _fb_decision
        final["resolved_by"] = {
            "level": "P3",
            "name": "未知场景兜底",
            "desc": "规则未覆盖的业务形态，宁可转人工也不静默放行",
        }
        final["reason"] = _fb_note
        trace.append({
            "level": "P3", "name": "未知场景兜底", "hit": True,
            "detail": _fb_note,
            "overrides": "P2 角色投票（原本判 accept）",
        })
    return final


def priority_levels():
    """给前端展示用的优先级层级说明。"""
    return LEVELS
