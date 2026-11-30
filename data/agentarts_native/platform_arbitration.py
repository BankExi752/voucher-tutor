# -*- coding: utf-8 -*-
"""VoucherTutor 五层仲裁 · AgentArts 代码节点版（自动生成，勿手改）。

来源：core/arbitration.py 的 resolve() + core/nexent.py 的 arbitrate()，原文投影。
依赖：全部为入参，不读进程内状态；AGENT_WEIGHTS 已内联。
一致性：由 tools/arbitration_parity.py 对拍保证。

平台沙箱注意：本文件不使用 eval / ast / hasattr。
"""
import math

AGENT_WEIGHTS = {'gatekeeper': 1.0, 'extractor': 1.2, 'rulekeeper': 1.5, 'nexent': 2.0, 'tutor': 1.3, 'auditor': 1.0, 'challenger': 0.8}
REJECT_CONFIDENCE_THRESHOLD = 0.5


def main(args: dict) -> dict:
    """AgentArts 代码节点入口。

    args["rule_hits"]        —— 上游规则节点的命中列表
    args["agent_votes"]      —— 各角色立场 [{"agent","vote","confidence"}]
    args["hard_check"]       —— 硬校验结果（可选）
    args["user_directive"]   —— 复核人显式意见（可选）
    args["evidence_conflict"]—— 票面录入冲突（可选）
    """
    import json as _json

    # 入参兼容三种形态：
    #   a) 平台按参数逐个传入（rule_hits / agent_votes 各是一个字段）
    #   b) rule_hits 字段里装了一个完整 JSON 对象 {...}
    #   c) rule_hits 字段里装了一个 JSON 数组 [...]
    _v = args.get("rule_hits")
    if isinstance(_v, str):
        try:
            _v = _json.loads(_v)
        except Exception:
            _v = None
    if isinstance(_v, dict):
        _payload = _v
    else:
        _payload = {"rule_hits": _v}

    def _pick(key, default):
        if args.get(key) is not None:
            val = args.get(key)
            if isinstance(val, str):
                try:
                    val = _json.loads(val)
                except Exception:
                    return default
            return val
        return _payload.get(key, default)

    rule_hits = _pick("rule_hits", []) or []
    if isinstance(rule_hits, dict):
        rule_hits = rule_hits.get("rule_hits", [])
    # 过滤掉非 dict 元素，避免下游 .get 崩
    rule_hits = [h for h in rule_hits if isinstance(h, dict)]
    agent_votes = _pick("agent_votes", []) or []
    agent_votes = [v for v in agent_votes if isinstance(v, dict)]
    hard_check = _pick("hard_check", None)
    user_directive = _pick("user_directive", None)
    evidence_conflict = _pick("evidence_conflict", None)
    # 凭证本身：未知场景兜底层要靠它判断「是不是规则覆盖不了的业务形态」
    voucher = _pick("voucher", None)
    if not isinstance(voucher, dict):
        voucher = {}

    res = resolve(rule_hits, agent_votes, AGENT_WEIGHTS, voucher=voucher,
                  hard_check=hard_check, user_directive=user_directive,
                  evidence_conflict=evidence_conflict)
    return {
        "decision": res.get("decision"),
        "confidence": res.get("confidence"),
        "resolved_by_level": (res.get("resolved_by") or {}).get("level"),
        "resolved_by_name": (res.get("resolved_by") or {}).get("name"),
        "trace_levels": [t.get("level") for t in (res.get("constraint_trace") or [])],
        "reason": res.get("reason"),
    }


# ---- SAFETY_ZH ----
SAFETY_ZH = "安全红线"


# ---- USER_ZH ----
USER_ZH = "用户指令"


# ---- HARD_ZH ----
HARD_ZH = "硬性财务规则"


# ---- CONFLICT_ZH ----
CONFLICT_ZH = "票面录入冲突"


# ---- ADVERSARIAL_ZH ----
ADVERSARIAL_ZH = "舞弊形态回放逃逸面"


# ---- ROLE_ZH ----
ROLE_ZH = "角色加权建议"


# ---- LEVELS ----
LEVELS = [
    {"level": "P-1", "name": SAFETY_ZH, "desc": "安全拦截，不可被任何层级覆盖"},
    {"level": "P0", "name": USER_ZH, "desc": "复核人显式处置意见"},
    {"level": "P1", "name": HARD_ZH, "desc": "程序算出的确定性财务结论，不接受投票推翻"},
    {"level": "P1.5", "name": CONFLICT_ZH, "desc": "票面与录入内容矛盾，可复算的事实，不接受投票推翻"},
    {"level": "P1.8", "name": ADVERSARIAL_ZH, "desc": "舞弊形态回放发现舞弊逃逸形态，不接受投票推翻"},
    {"level": "P2", "name": ROLE_ZH, "desc": "各角色按权重×置信度加权，仅在前述层未命中时生效"},
]


# ---- _hard_from_hardcheck ----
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


# ---- _coerce_directive ----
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


# ---- _user_directive ----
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


# ---- HARD_HINT_KEYS ----
# 硬性规则层的语义标识（用于从 hardcheck / rule_hits 里识别）
HARD_HINT_KEYS = ("balance", "lodging", "entertain", "approval", "duplicate", "security")


# ---- _is_hard_hit ----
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


# ---- resolve ----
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
    final = _nexent_arbitrate(rule_hits, agent_votes, weights)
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
        final = _nexent_arbitrate(rule_hits, screened, weights)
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


# ---- _entropy ----
def _entropy(probs: list) -> float:
    s = sum(probs)
    if s <= 0:
        return 1.0
    p = [x / s for x in probs]
    return -sum(x * math.log(x + 1e-9) for x in p if x > 0)


# ---- arbitrate ----
def _nexent_arbitrate(rule_hits: list, agent_votes: list, weights: dict) -> dict:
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
    elif top["confidence"] < REJECT_CONFIDENCE_THRESHOLD:
        decision = "reject"
        reason = ("结论置信度 %.2f 低于拒识阈值 %.2f（最高票也未过半，"
                  "分布过于分散，不强行下结论）"
                  % (top["confidence"], REJECT_CONFIDENCE_THRESHOLD))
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


# ---- fallback.BUSINESS_KEYWORDS ----
# 12 类业务实质关键词。这些场景的判断需要票面之外的上下文
# （业务发生年度、资金性质、合同状态），现行规则无法可靠覆盖。
BUSINESS_KEYWORDS = (
    "预付卡", "充值", "押金", "保证金", "代垫", "垫付",
    "跨年", "上年", "去年", "预付", "购物卡", "礼品卡", "分期", "摊销",
)


# ---- fallback.SCENE_GROUPS ----
# 命中的场景归类，用于在提示里说清「属于哪一类未覆盖形态」
SCENE_GROUPS = {
    "预付卡": ("预付卡", "充值", "购物卡", "礼品卡"),
    "押金保证金": ("押金", "保证金"),
    "代垫款": ("代垫", "垫付"),
    "跨年度费用": ("跨年", "上年", "去年"),
    "预付款": ("预付",),
    "分期摊销": ("分期", "摊销"),
}


# ---- fallback._text_of ----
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


# ---- fallback.detect ----
def detect(voucher):
    """返回命中的场景组列表；空列表表示不属于已知的未覆盖形态。"""
    txt = _text_of(voucher)
    if not txt.strip():
        return []
    return [g for g, kws in SCENE_GROUPS.items() if any(k in txt for k in kws)]


# ---- fallback.apply ----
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


# ---- fallback 命名空间 ----
class _UnknownSceneFallback:
    BUSINESS_KEYWORDS = BUSINESS_KEYWORDS
    SCENE_GROUPS = SCENE_GROUPS
    detect = staticmethod(detect)
    apply = staticmethod(apply)

_unknown_scene_fallback = _UnknownSceneFallback()
