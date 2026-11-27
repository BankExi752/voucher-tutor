"""
core/deliberation.py —— 分歧检测与仲裁留痕（多智能体"在干活"的可验证证据）。

评委最直接的三个问题，本模块用运行时真实数据回答，不写一句宣传语：
  1) 谁和谁冲突了？冲突点是什么？
  2) 最后谁拍板？依据是什么？
  3) 角色之间真的互相看过对方的结论吗？

设计原则：**只推导，不编造**。
  - 七个角色意见一致 -> 如实报"本次无实质分歧"，并给出共识分组；
  - 真有冲突 -> 列出每一方的立场、依据、置信度；
  - 仲裁结果与依据直接取自 Nexent 的加权计票，不二次加工。

数据来源全部是运行时现场：
  agent_views   各角色最终立场
  deliberation  讨论消息（PROPOSE / CHALLENGE / REBUTTAL / VOTE）
  rule_hits     规则命中清单
  subject_rec   科目决策树结果（候选 + 被排除候选 + 决策路径）
  reads         角色间读取关系（由 agents/base.py 的 ctx.observe 在真实读取点记录）
"""
import math

# ---------------------------------------------------------------------------
# 角色与立场的业务化命名（前端直接用，不再让前端各写一份映射）
# ---------------------------------------------------------------------------
ROLE_NAMES = {
    "gatekeeper": "安全检查",
    "extractor": "要素识别",
    "rulekeeper": "准则比对",
    "tutor": "教学建议",
    "auditor": "过程复核",
    "challenger": "疑点复核",
    "nexent": "最终判定",
}

ROLE_ORDER = ["gatekeeper", "extractor", "rulekeeper", "tutor",
              "auditor", "challenger", "nexent"]

# 每个角色"产出"了什么（讨论链里展示谁把什么交给了下游）
ROLE_WRITES = {
    "gatekeeper": "安全扫描结论",
    "extractor": "票面要素（金额/日期/销方）",
    "rulekeeper": "规则命中清单",
    "tutor": "科目候选与复核通道选择",
    "auditor": "链路一致性结论",
    "challenger": "质疑与舞弊形态回放意见",
    "nexent": "加权仲裁结论",
}

# 立场 -> 会计看得懂的说法
STANCE_TEXT = {
    "safe": "放行", "block": "拦截恶意输入",
    "extracted": "要素齐全", "reject(unreadable)": "票面无法识别",
    "compliant": "符合规定", "compliant(info)": "符合规定",
    "violation(warn)": "发现问题", "violation(block)": "发现严重问题",
    "reject": "不予通过", "consistent": "过程自洽", "inconsistent": "过程有矛盾",
    "no-conflict": "无疑点", "low-confidence": "存在疑点",
    "auto": "可直接处理", "llm": "已升级深度复核",
    "accept": "接受", "flag": "需复核",
    "abstained": "弃权",   # 【v3.10.7】Challenger 安全拦截时弃权
}

# 【v3.10.7】abstain 是"弃权"，不是第四种结论。加进来只是为了让
# 展示层能把"弃权"这个词印出来 —— 计票分布里永远只有三档。
VOTE_TEXT = {"accept": "通过", "flag": "需复核", "reject": "不予通过",
             "abstain": "弃权"}

# ---------------------------------------------------------------------------
# 分歧类型：按"冲突的性质"分，而不是按"谁反对谁"分
#
# 评委的分类口径：
#   数据冲突 —— 票面读错了（同一张票，两个角色读到的事实不一样）
#   规则冲突 —— 制度理解不同（同一件事，两边援引的准则/口径不一样）
#   结论冲突 —— 结论选 A 还是 B（科目选哪个、通过还是不通过）
# ---------------------------------------------------------------------------
CONFLICT_KINDS = {
    "data": {
        "name": "数据冲突",
        "question": "票面事实读得不一样吗？",
        "resolve": "以票面原件为准：重新识别要素（OCR 原文 + 分录明细）后重新对齐；"
                   "识别置信度不足时直接转人工，不做取舍。",
    },
    "rule": {
        "name": "规则冲突",
        "question": "对同一条制度理解不一样吗？",
        "resolve": "以规则库版本（rules.json 的 version + clause）为唯一口径，"
                   "按「孰严」原则处理多限额并存；规则版本不一致的以最新版本重算。",
    },
    "conclusion": {
        "name": "结论冲突",
        "question": "结论本身选哪一个？",
        "resolve": "按优先级收敛：硬性财务规则 > 角色加权建议；"
                   "权重×置信度只用于 P2 层，不得推翻硬性规则。",
    },
}


# 角色立场 -> 投票（与编排器计票口径完全一致，抽到这里避免两处各写一份）
VOTE_MAP = {
    "gatekeeper": {"safe": "accept", "block": "reject"},
    "extractor": {"extracted": "accept", "reject(unreadable)": "reject"},
    "rulekeeper": {"compliant": "accept", "compliant(info)": "accept",
                   "violation(warn)": "flag", "violation(block)": "reject"},
    "tutor": {"auto": "accept", "llm": "flag", "reject": "reject"},
    "auditor": {"consistent": "accept", "inconsistent": "reject"},
    "challenger": {"no-conflict": "accept", "low-confidence": "flag"},
    "nexent": {},
}


def vote_of(name, position):
    """某角色的立场折算成票（accept / flag / reject / abstain）。

    【v3.10.7 修复】默认值从 "accept" 翻转为 "abstain"。
    原实现对**未登记的立场**一律返回 "accept"，等于「没登记 = 同意入账」。
    实测后果：Challenger 在安全门拦截时输出 position="abstained"
    （agents/roles.py:792，明确弃权），因不在 VOTE_MAP 中被折算成
    一张 0.72 的同意票，P2 计票把"弃权"写成了"共识落于 accept"。
    "未知即放行"是这类系统里最危险的默认值：不报错、不留痕，
    只在数值上悄悄向放行倾斜。改为弃权后，漏登记最多让某个角色
    少说一句话，绝不会让它凭空投出一张同意票。
    """
    if name == "nexent":
        return position if position in ("accept", "flag", "reject") else "abstain"
    return VOTE_MAP.get(name, {}).get(position or "", "abstain")


# ---------------------------------------------------------------------------
# 【v3.10.6】结论票 vs 程序票
#
# 7 个角色里，真正有权判定"这张票能不能入账"的只有准则比对（rulekeeper）与
# 最终判定（nexent）。其余角色的立场说的是**本环节有没有发现异常**：
#   gatekeeper safe        安全检查没发现注入/伪造
#   extractor  extracted   要素抽取成功
#   auditor    consistent  票面与分录勾稽一致
#   challenger no-conflict 没发现舞弊形态
#   tutor      auto/llm    讲解由模板/大模型生成（与合规无关）
# 把"没发现问题"当成同意入账的票计入加权，会让职能角色越多、违规越难被 flag。
# 实测：一张缺摘要的小额票 4 个角色投"本环节无异常"，真违规被稀释到
# flag 0.514 / accept 0.486，差 0.028 就翻转。
#
# 口径：程序票**只收异议、不收同意**。
#   「我发现了异常」是实证据，照常计入；
#   「我没发现异常」不是证据，不计入。
# ---------------------------------------------------------------------------
PROCEDURAL_ACCEPT = {
    "gatekeeper": {"safe"},
    "extractor": {"extracted"},
    "auditor": {"consistent"},
    "challenger": {"no-conflict"},
    "tutor": {"auto", "llm"},
}

# 弃权立场：说的是"讲解怎么生成的"，与合规两个方向都无关，既不投同意也不投异议。
# tutor 的 auto=模板生成、llm=大模型生成 —— 与"这张票有没有问题"毫无关系。
# 旧实现把 llm 折成 flag 票（1.3 × 0.65 = 0.845），凭空给正常票制造了 0.11 的
# 反对票筹码。只删"程序性同意"而不删这条，会出现"抽掉正证据、留下假证据"，
# 置信度反而下降（实测 0.888 -> 0.810），必须一起改。
PROCEDURAL_ABSTAIN = {
    "tutor": {"auto", "llm"},
}

# 【v3.10.7】与角色无关的弃权立场：任何角色说出这些立场都算弃权。
# "abstained" 由 Challenger 在安全门拦截时输出（agents/roles.py:792）。
ABSTAIN_POSITIONS = {"abstained"}


def _is_procedural_accept(name, position):
    """该立场是否属于「程序性通过」——即不计入结论分布的那种同意。"""
    return (position or "") in PROCEDURAL_ACCEPT.get(name, ())


def _is_procedural_abstain(name, position):
    """该立场是否与合规无关（弃权）：不投同意，也不投异议。"""
    _p = position or ""
    # 【v3.10.7】先判全局弃权立场（任何角色说出 "abstained" 都是弃权），
    # 再判角色专属弃权（tutor 的 auto/llm 说的是"讲解怎么生成的"）。
    if _p in ABSTAIN_POSITIONS:
        return True
    return _p in PROCEDURAL_ABSTAIN.get(name, ())


def is_advisory(name, position):
    """别名：程序票（保留旧名，供外部/前端调用）。"""
    return _is_procedural_accept(name, position)


def is_abstain(name, position):
    """别名：弃权票（保留给外部/前端调用）。"""
    return _is_procedural_abstain(name, position)


def counts_as_conclusion(name, position):
    """该立场是否计入结论分布。

    程序性同意不计（"没发现问题"不是"同意入账"的证据），
    弃权不计（"讲解已生成"与合规无关），
    其余（含全部否定性立场）都计。
    """
    return not (_is_procedural_accept(name, position)
                or _is_procedural_abstain(name, position))


def stance_text(position):
    return STANCE_TEXT.get(position or "", position or "—")


def role_name(key):
    return ROLE_NAMES.get(key, key)


# ---------------------------------------------------------------------------
# 分歧检测
# ---------------------------------------------------------------------------
def _pos(role, view, vote=None):
    """统一一条立场记录。"""
    p = (view or {}).get("position", "")
    _v = vote or vote_of(role, p)
    return {
        "role": role,
        "role_name": role_name(role),
        "stance": stance_text(p),
        "stance_raw": p,
        "vote": _v,
        "confidence": round(float((view or {}).get("confidence") or 0), 3),
        "detail": ((view or {}).get("note") or "").strip(),
        # 【v3.10.6】程序性"无异常"不计入结论；"讲解已生成"弃权；任何异议都计入
        "procedural_accept": bool(_is_procedural_accept(role, p) and _v == "accept"),
        "abstain": bool(_is_procedural_abstain(role, p)),
        "counts_as_conclusion": bool(counts_as_conclusion(role, p)),
    }


def detect_divergences(views, rule_hits, subject_rec, deliberation, seed_subject=""):
    """从真实运行数据里找出分歧。没有分歧就返回空列表，绝不编造。

    分歧按性质分三类（data / rule / conclusion），对应评委的三个追问：
      数据冲突 —— 票面读错；规则冲突 —— 制度理解不同；结论冲突 —— 选 A 还是 B。
    """
    divs = []

    # ---------- 1) 数据冲突（票面事实读得不一样）----------
    # 判据：要素识别角色认定"票面无法识别"，而其它角色照常给出了结论；
    #       或规则命中里出现票面自相矛盾类（金额栏与分录合计不一致等）。
    ex = views.get("extractor") or {}
    others = {k: v for k, v in (views or {}).items()
              if k not in ("extractor", "nexent")}
    if str(ex.get("position")) == "reject(unreadable)" and others:
        positions = [_pos("extractor", ex)]
        for k in ROLE_ORDER:
            if k in others:
                positions.append(_pos(k, others[k]))
        data_hits = [h for h in (rule_hits or [])
                     if str(h.get("rule_id") or "").startswith(
                         ("SEM-SCALE", "SEM-TEXTAMOUNT", "SEM-SIGN", "SEM-DUP"))]
        divs.append({
            "kind": "data",
            "kind_name": CONFLICT_KINDS["data"]["name"],
            "topic": "数据冲突（票面事实读得不一致）",
            "positions": positions,
            "groups": [{"vote": "", "label": "一方认定票面不可用，其它角色照常复核",
                        "roles": [p["role_name"] for p in positions],
                        "role_keys": [p["role"] for p in positions]}],
            "conflict_level": "高",
            "resolution": CONFLICT_KINDS["data"]["resolve"],
            "resolver": "转人工（票面事实未对齐前不作结论）",
            "basis": ("票面自相矛盾规则：" + "、".join(h.get("rule_id") for h in data_hits)
                      if data_hits else "要素识别判定票面无法识别，但其它角色给出了结论"),
        })

    # ---------- 2) 规则冲突（制度理解不同）----------
    # 判据：准则比对认定违规，而疑点复核认定无疑点 —— 这是最典型的真分歧。
    rk = views.get("rulekeeper") or {}
    ch = views.get("challenger") or {}
    if "violation" in str(rk.get("position", "")) and str(ch.get("position")) == "no-conflict":
        ids = [h.get("rule_id") for h in (rule_hits or []) if h.get("rule_id")]
        divs.append({
            "kind": "rule",
            "kind_name": CONFLICT_KINDS["rule"]["name"],
            "topic": "规则冲突（对同一条制度理解不同）",
            "positions": [
                _pos("rulekeeper", rk),
                _pos("challenger", ch),
            ],
            "groups": [
                {"vote": "flag", "label": "认定为有问题",
                 "roles": ["准则比对"], "role_keys": ["rulekeeper"]},
                {"vote": "accept", "label": "认定为无疑点",
                 "roles": ["疑点复核"], "role_keys": ["challenger"]},
            ],
            "conflict_level": "中",
            "resolution": CONFLICT_KINDS["rule"]["resolve"],
            "resolver": "准则比对（确定性依据）+ 仲裁",
            "basis": ("命中规则：" + "、".join(ids[:6]) if ids else "规则层命中"),
        })

    # ---------- 3) 结论冲突（结论选 A 还是 B）----------
    # 3a) 结论表决分歧
    # 仲裁者（nexent）是裁判，不算"分歧参与方"，它的立场即最终结论。
    # 【v3.10.6】只有计入结论的立场才参与"结论冲突"分组：
    # 弃权（讲解已生成）与程序性通过（本环节无异常）都不构成结论对立，
    # 把它们塞进分组会凭空造出一场不存在的分歧。
    voters = [k for k in views.keys()
              if k != "nexent"
              and counts_as_conclusion(k, (views.get(k) or {}).get("position", ""))]
    groups = {"accept": [], "flag": [], "reject": []}
    for k in voters:
        groups[vote_of(k, views[k].get("position", ""))].append(k)
    active = {g: rs for g, rs in groups.items() if rs}
    if len(active) > 1:
        positions = []
        for k in ROLE_ORDER:
            if k in voters:
                positions.append(_pos(k, views[k]))
        divs.append({
            "kind": "conclusion",
            "kind_name": CONFLICT_KINDS["conclusion"]["name"],
            "topic": "结论冲突（通过 / 需复核 / 不予通过）",
            "positions": positions,
            "groups": [{"vote": g, "label": VOTE_TEXT[g],
                        "roles": [role_name(r) for r in rs],
                        "role_keys": rs}
                       for g, rs in sorted(active.items(),
                                           key=lambda kv: -len(kv[1]))],
            "conflict_level": ("高" if "reject" in active and "accept" in active
                               else "中" if len(active) >= 2 else "低"),
            "_resolution_key": "vote",
        })

    # 3b) 科目判定分歧（同属结论冲突：科目选哪个）
    cands = (subject_rec or {}).get("candidates") or []
    excluded = (subject_rec or {}).get("excluded") or []
    if cands:
        positions = []
        if seed_subject:
            positions.append({
                "role": "accountant", "role_name": "会计填报",
                "stance": seed_subject, "stance_raw": seed_subject,
                "vote": "", "confidence": None,
                "detail": "会计在凭证上手工填写的科目",
            })
        top = cands[0]
        positions.append({
            "role": "tutor", "role_name": role_name("tutor"),
            "stance": top.get("subject"),
            "stance_raw": top.get("subject"),
            "vote": "", "confidence": round(float(top.get("confidence") or 0), 3),
            "detail": (top.get("why") or "")[:200],
        })
        for c in cands[1:3]:
            positions.append({
                "role": "tutor_alt", "role_name": "候选科目",
                "stance": c.get("subject"),
                "stance_raw": c.get("subject"),
                "vote": "", "confidence": round(float(c.get("confidence") or 0), 3),
                "detail": (c.get("why") or "")[:160],
            })
        for e in excluded[:2]:
            positions.append({
                "role": "excluded", "role_name": "被排除候选",
                "stance": e.get("subject"),
                "stance_raw": e.get("subject"),
                "vote": "", "confidence": None,
                "detail": ("因规则 %s 被排除：%s" % (
                    e.get("rule_id"), e.get("msg") or e.get("clause") or ""))[:200],
            })
        # 只有当确实存在"不同科目并列"时才算分歧
        distinct = {p.get("stance") for p in positions if p.get("stance")}
        if len(distinct) > 1:
            ev = ((top.get("evidence") or {}).get("notes") or [])
            path = (subject_rec or {}).get("path_text") or ""
            divs.append({
                "kind": "conclusion",
                "kind_name": CONFLICT_KINDS["conclusion"]["name"],
                "topic": "结论冲突（科目选哪一个）",
                "positions": positions,
                "groups": [{"vote": "", "label": "候选与排除",
                            "roles": [p["role_name"] for p in positions],
                            "role_keys": [p["role"] for p in positions]}],
                "conflict_level": "低" if float(top.get("confidence") or 0) >= 0.6 else "中",
                "resolution": CONFLICT_KINDS["conclusion"]["resolve"],
                "resolver": role_name("tutor"),
                "basis": ("决策路径：%s" % path if path else "") +
                         (("；判定要点：" + "；".join(ev[:3])) if ev else ""),
            })

    return divs


# ---------------------------------------------------------------------------
# 仲裁记录
# ---------------------------------------------------------------------------
def build_arbitration(views, tallies, weights, final, uncertainty=None):
    """把 Nexent 的加权仲裁过程完整摊开：谁投了什么、权重多少、贡献多少、怎么落到结论。

    两组数字必须分清，否则会让人以为系统算错了：
      vote_tallies      —— 角色加权票（纯粹由各角色的票 × 权重 × 置信度累加）
      final_distribution —— 仲裁后的最终分布（角色加权票 + 规则修正 + 归一化）
    两者不同是因为规则层还会对"合规无问题"做一次基准修正。
    """
    votes = []
    for k in ROLE_ORDER:
        if k not in views:
            continue
        v = views[k]
        p = v.get("position", "")
        vote = vote_of(k, p)
        w = float(weights.get(k, 1.0))
        conf = float(v.get("confidence") or 0)
        _abs = bool(_is_procedural_abstain(k, p))
        _proc = bool(_is_procedural_accept(k, p) and vote == "accept")
        votes.append({
            "role": k, "role_name": role_name(k),
            "stance": stance_text(p), "stance_raw": p,
            "vote": vote,
            # 弃权行不能显示成"需复核"：那会让计票表说 tutor 反对，
            # 而仲裁根本没算它 —— 又是一屏两套数。
            # 【v3.10.7c】程序票不能显示成纯「通过」——表格里「投票=通过」
            # 配「加权贡献=0.00」是自相矛盾，读者会以为算错了。
            "vote_label": ("弃权（不计）" if _abs
                           else ("通过（程序票·不计）" if _proc
                                 else VOTE_TEXT.get(vote, vote))),

            "confidence": round(conf, 3),
            "weight": w,
            # 程序性通过不计入计票，贡献如实记为 0（并标注原因），
            # 否则表格里"加权贡献"会与上面的加权票自相矛盾。
            "contribution": 0.0 if (_proc or _abs) else round(w * conf, 3),
            "counted": not (_proc or _abs),
            "advisory": _proc,
            "abstain": _abs,
            "is_resolver": k == "nexent",
        })
    dist = [{"label": VOTE_TEXT.get(c.get("label"), c.get("label")),
             "raw": c.get("label"),
             "confidence": round(float(c.get("confidence") or 0), 3)}
            for c in ((final or {}).get("candidates") or [])]
    return {
        "resolver": "nexent",
        "resolver_name": role_name("nexent"),
        "method": "加权仲裁（权重 × 置信度）+ 规则硬约束",
        "vote_tallies": {k: round(float(v), 3) for k, v in (tallies or {}).items()},
        "procedural_accept_roles": [x["role_name"] for x in votes
                                    if x.get("advisory") and x.get("counted") is False],
        "abstained_roles": [x["role_name"] for x in votes if x.get("abstain")],
        "tally_rule": ("程序票只收异议不收同意：「本环节无异常」不是「同意入账」的证据；"
                       "「讲解已生成」与合规无关，弃权不计"),
        "final_distribution": dist,
        "weights": {k: float(weights.get(k, 1.0)) for k in views.keys() if k != "nexent"},
        "votes": votes,
        "reason": (final or {}).get("reason") or (views.get("nexent") or {}).get("note") or "",
        "final_decision": (final or {}).get("decision") or (views.get("nexent") or {}).get("position"),
        "uncertainty": round(float(uncertainty if uncertainty is not None
                                   else (final or {}).get("uncertainty") or 0), 3),
        "candidates": (final or {}).get("candidates") or [],
    }


# ---------------------------------------------------------------------------
# 讨论链（角色可见性拓扑）
# ---------------------------------------------------------------------------
def build_communication(reads, deliberation, views):
    """谁读取了谁的产出 —— 全部来自运行时读取点记录（ctx.observe），非人工编写。"""
    edges = []
    for reader in ROLE_ORDER:
        src = (reads or {}).get(reader)
        if not src:
            continue
        for s in src:
            if s == "all":
                for producer in ROLE_ORDER:
                    if producer in (reader, "nexent"):
                        continue
                    if producer in (views or {}):
                        edges.append({
                            "from": producer, "from_name": role_name(producer),
                            "to": reader, "to_name": role_name(reader),
                            "via": "读取其立场",
                        })
            else:
                if s in (views or {}) or s in ROLE_NAMES:
                    edges.append({
                        "from": s, "from_name": role_name(s),
                        "to": reader, "to_name": role_name(reader),
                        "via": ROLE_WRITES.get(s, "产出"),
                    })
    # 交互消息（质疑 / 反驳 / 询问）—— 讨论链上真正"吵"起来的部分
    interactions = []
    for m in (deliberation or []):
        t = str(m.get("type") or "")
        if t in ("CHALLENGE", "REBUTTAL", "QUERY", "ANSWER"):
            interactions.append({
                "from": m.get("agent"), "from_name": role_name(m.get("agent")),
                "type": t,
                "type_text": {"CHALLENGE": "发起质疑", "REBUTTAL": "重新表态",
                              "QUERY": "提出询问", "ANSWER": "回应询问"}.get(t, t),
                "target": m.get("target") or "",
                "target_text": "、".join(role_name(x.strip())
                                        for x in str(m.get("target") or "").split(",")
                                        if x.strip()) if m.get("target") else "",
                "position": stance_text(m.get("position")),
                "confidence": m.get("confidence"),
                "note": m.get("note") or "",
            })
    return {
        "edges": edges,
        "interactions": interactions,
        "participants": [k for k in ROLE_ORDER if k in (views or {})],
        "writes": [{"role": k, "role_name": role_name(k), "writes": ROLE_WRITES.get(k, "")}
                   for k in ROLE_ORDER if k in (views or {})],
    }


# ---------------------------------------------------------------------------
# 组装报告
# ---------------------------------------------------------------------------
def build_report(views, rule_hits, subject_rec, deliberation, tallies, weights,
                 final, reads, seed_subject=""):
    """把分歧、共识、仲裁、讨论链合成一份可直接展示的报告。"""
    views = views or {}
    divs = detect_divergences(views, rule_hits, subject_rec, deliberation, seed_subject)
    arb = build_arbitration(views, tallies, weights, final)

    # 表决分歧的"仲裁结果"直接引用仲裁记录
    for d in divs:
        if d.get("_resolution_key") == "vote":
            d["resolution"] = "仲裁结论：%s" % VOTE_TEXT.get(
                arb.get("final_decision"), arb.get("final_decision") or "—")
            d["resolver"] = "%s（仲裁）" % arb["resolver_name"]
            t = arb.get("vote_tallies") or {}
            dist = arb.get("final_distribution") or []
            d["basis"] = ("角色加权票：%s；仲裁后分布：%s；权重 %s；%s" % (
                "、".join("%s=%.2f" % (VOTE_TEXT.get(k, k), v) for k, v in t.items()),
                "、".join("%s %.0f%%" % (x.get("label"), float(x.get("confidence") or 0) * 100)
                          for x in dist) or "无",
                "、".join("%s=%.1f" % (role_name(k), w)
                          for k, w in (arb.get("weights") or {}).items()),
                arb.get("reason") or ""))
            d.pop("_resolution_key", None)
        else:
            d.pop("_resolution_key", None)

    # 共识分组：立场一致的角色
    consensus = []
    by_vote = {}
    for k in views:
        if k == "nexent":
            continue
        # 【v3.10.7】弃权与程序票不参与"立场一致"的统计：
        # 两个角色都没表态，不叫"两人意见一致"。
        _pv = views[k].get("position", "")
        if not counts_as_conclusion(k, _pv):
            continue
        by_vote.setdefault(vote_of(k, _pv), []).append(k)
    for v, rs in by_vote.items():
        if len(rs) >= 2:
            consensus.append({
                "stance": VOTE_TEXT.get(v, v),
                "roles": [role_name(r) for r in rs],
                "role_keys": rs,
            })

    return {
        "has_divergence": bool(divs),
        "divergences": divs,
        "consensus": consensus,
        "arbitration": arb,
        "communication": build_communication(reads, deliberation, views),
        "summary": {
            "participants": len(views),
            "messages": len(deliberation or []),
            "divergence_count": len(divs),
            "interaction_count": len([m for m in (deliberation or [])
                                      if str(m.get("type")) in ("CHALLENGE", "REBUTTAL", "QUERY")]),
            "edge_count": len(build_communication(reads, deliberation, views)["edges"]),
        },
    }


# ---------------------------------------------------------------------------
# 可复现性自检
# ---------------------------------------------------------------------------
def _fingerprint(result):
    """把一次复核结果压成可比对的指纹。

    分两组，这是关键：
      core    —— 判定结论层面的量（结论/置信度/命中规则/建议科目/各角色立场）。
                若这组随复核次数漂移，说明存在随机性，多智能体就只是包装过的单次采样。
      context —— 说明性文字（各角色的 note）。记忆层会跨凭证学习并改写说明，
                这里变化是**有意的学习**，不是随机性，必须与 core 分开看。
    """
    hits = result.get("rule_hits") or []
    cands = (result.get("subject_recommendation") or {}).get("candidates") or []
    top = cands[0] if cands else {}
    views = result.get("agent_views") or {}
    return {
        "core": {
            "decision": result.get("decision"),
            "confidence": round(float(result.get("confidence") or 0), 3),
            "rule_ids": sorted(str(h.get("rule_id")) for h in hits if h.get("rule_id")),
            "top_subject": top.get("subject"),
            "top_score": round(float(top.get("confidence") or 0), 3),
            "positions": {k: (v or {}).get("position") for k, v in sorted(views.items())},
        },
        "context": {
            "notes": {k: ((v or {}).get("note") or "")[:200]
                      for k, v in sorted(views.items())},
        },
    }


CORE_FIELD_TEXT = {
    "decision": "结论", "confidence": "综合置信度", "rule_ids": "命中规则",
    "top_subject": "建议科目", "top_score": "科目可信度", "positions": "各角色立场",
}


def reproducibility_report(runs):
    """对同一凭证的多次复核逐项比对，给出"是否确定"的结论。"""
    runs = list(runs or [])
    if not runs:
        return {"runs": 0, "stable": None, "core_diffs": [], "context_diffs": [],
                "conclusion": "没有可比对的复核结果"}
    base = _fingerprint(runs[0])
    core_diffs = []
    ctx_diffs = []
    for i, r in enumerate(runs[1:], start=2):
        cur = _fingerprint(r)
        changed = [k for k in base["core"] if base["core"].get(k) != cur["core"].get(k)]
        if changed:
            core_diffs.append({"run": i,
                               "changed_fields": changed,
                               "field_text": [CORE_FIELD_TEXT.get(k, k) for k in changed],
                               "before": {k: base["core"].get(k) for k in changed},
                               "after": {k: cur["core"].get(k) for k in changed}})
        nchanged = [k for k in base["context"]
                    if base["context"].get(k) != cur["context"].get(k)]
        if nchanged:
            ctx_diffs.append({"run": i, "changed_fields": nchanged})
    stable = not core_diffs
    txt = ("同一张凭证连续复核 %d 次，结论、综合置信度、命中规则、建议科目与各角色立场"
           "逐项完全一致 —— 本判定链路不含随机采样。" % len(runs)) if stable else \
          ("同一张凭证的 %d 次复核在「%s」上出现差异，判定链路存在不稳定因素，需排查。"
           % (len(runs), "、".join(CORE_FIELD_TEXT.get(k, k)
                                  for k in core_diffs[0]["changed_fields"])))
    if ctx_diffs and stable:
        _runs = "、".join("第 %d 次复核" % d["run"] for d in ctx_diffs)
        txt += ("（context 层差异说明：%s 的角色说明文字与首次不同。来源：各角色 note 中"
                "携带记忆层画像 hint，记忆层会随跨凭证学习持续更新画像，说明文字随之微调；"
                "core 层（结论/置信度/命中规则/科目/立场）逐项一致，该差异属有意设计，"
                "不影响判定结论。）" % _runs)
    return {
        "runs": len(runs),
        "stable": stable,
        "core_diffs": core_diffs,
        "context_diffs": ctx_diffs,
        "core_fingerprint": base["core"],
        "checked_fields": ["结论", "综合置信度", "命中规则", "建议科目", "科目可信度", "各角色立场"],
        "conclusion": txt,
    }
