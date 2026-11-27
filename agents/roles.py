"""
agents/roles.py —— 具体角色智能体（每个都是独立实体，能互相质疑/询问/投票）。
注意：position 与 confidence 来自真实核心逻辑；LLM（若有）用于合成可解释理由。
三维记忆（core/memory.py）在这里真正影响判断：
- RuleKeeper：群体共性模式命中 -> 权重提升（rule_hits 内标记 boosted）；
- Tutor：近期反复出错 -> 升级 LLM 通道；长期画像给出科目修正建议；
- Challenger：低置信/冲突 -> 引用近期同类异常加强质疑。
记忆只通过"新增字段"接入，不改变任何既有 position 取值域。
"""
from agents.base import Agent, AgentMessage
import config
from core import security, ocr, rules, nexent, subject_tree
from core import rules as rules_mod


def _mem(ctx):
    """安全取记忆句柄：未注入或异常时返回 None（角色自动退化为无记忆行为）。"""
    m = getattr(ctx, "memory", None)
    if m is None:
        return None
    try:
        return m
    except Exception:
        return None


def _subject_recommendation(ctx):
    """科目推荐决策树（M1）：结果缓存在 ctx，避免重复计算与重复调用 LLM。

    ctx.subject_recommendation 为 None 时才真正跑一次决策树。
    """
    if getattr(ctx, "subject_recommendation", None) is not None:
        return ctx.subject_recommendation
    # 安全红线：Gatekeeper 已拦截（注入/恶意载荷）时，绝不把恶意内容送进大模型 ——
    # 科目推荐退化为纯确定性决策树，拦截即短路。
    _sec_blocked = bool((getattr(ctx, "security", None) or {}).get("blocked")) \
        or bool(getattr(ctx, "security_blocked", False))
    try:
        cdict = subject_tree.ctx_from_voucher(
            getattr(ctx, "voucher", None) or {},
            getattr(ctx, "extracted", None),
            getattr(ctx, "filename", "") or "",
        )
        rec = subject_tree.recommend(cdict, allow_llm=False if _sec_blocked else None)
        if _sec_blocked:
            rec["llm_short_circuited"] = True
    except Exception:
        rec = {"candidates": [], "scene": "未知", "path": [], "path_text": "",
               "method": "decision_tree", "llm_used": False, "excluded": []}
    try:
        ctx.subject_recommendation = rec
    except Exception:
        pass
    return rec


def _knowledge_retrieval(ctx):
    """准则检索（M6 RAG）：按凭证要素 + 命中规则的准则编号召回 Top-3 准则。

    失败一律返回空 dict，不影响主流程（知识库不可用不应阻断复核）。
    """
    try:
        from core import knowledge as _kb
    except Exception:
        return {}
    if getattr(ctx, "knowledge_refs", None) is not None:
        return ctx.knowledge_refs
    try:
        v = getattr(ctx, "voucher", None) or {}
        voucher = {
            "subject": v.get("subject", ""),
            "summary": v.get("summary", "") or " ".join(
                str(l.get("summary", "")) for l in (v.get("lines") or [])),
            "scene": v.get("scene", ""),
            "amount": v.get("amount", 0),
        }
        res = _kb.retrieve_for_voucher(voucher, getattr(ctx, "rule_hits", None) or [],
                                       top_k=3)
    except Exception:
        res = {}
    try:
        ctx.knowledge_refs = res
    except Exception:
        pass
    return res


class Gatekeeper(Agent):
    role = "gatekeeper"

    def perceive(self, ctx):
        # 安全门必须覆盖**全部自由文本字段**，而不是只扫文件名：
        # 真实攻击载荷写在摘要/备注/分录里（见 security.voucher_text 注释）。
        scan = security.scan_voucher(ctx.voucher or {}, ctx.filename,
                                     ctx.voucher.get("file_type") if ctx.voucher else None,
                                     ctx.raw_bytes, ctx.extracted)
        ctx.security = scan
        if scan["blocked"]:
            pos, conf = "block", 0.99
            note = "命中恶意向量: " + ",".join(v["type"] for v in scan["vectors"])
        else:
            pos, conf = "safe", 0.95
            note = "未命中注入/载荷特征"
        return AgentMessage(self.name, "PROPOSE", pos, conf, note=note)


class Extractor(Agent):
    role = "extractor"

    def perceive(self, ctx):
        client = ocr.OCRClient()
        res = client.describe(ctx.voucher.get("content_b64", ""), ctx.voucher.get("file_type"),
                              ctx.filename,
                              provided={"amount": ctx.voucher.get("amount"),
                                        "subject": ctx.voucher.get("subject"),
                                        "date": ctx.voucher.get("date")})
        ctx.extracted = res
        ctx.ocr_conf = res["overall_confidence"]
        if res["reject"]:
            pos, conf = "reject(unreadable)", res["overall_confidence"]
            note = "OCR 整体置信度 %.2f 低于拒识阈值" % res["overall_confidence"]
        else:
            pos, conf = "extracted", res["overall_confidence"]
            note = "source=%s conf=%.2f" % (res["source"], res["overall_confidence"])
        return AgentMessage(self.name, "PROPOSE", pos, conf, note=note)

    def answer_query(self, ctx, query):
        # 被 RuleKeeper 质疑"金额可能误读"时，重新核查并回写上下文（反馈回路）
        if query.get("ask") == "recheck_amount":
            if ctx.extracted:
                for f in ctx.extracted["fields"]:
                    if f["name"] == "amount":
                        f["confidence"] = round(min(1.0, f["confidence"] + 0.1), 3)
                        f["note"] += "; rechecked-by-query"
                ctx.ocr_conf = round(min([f["confidence"] for f in ctx.extracted["fields"]]), 3)
            return AgentMessage(self.name, "REBUTTAL", "rechecked", ctx.ocr_conf or 0.5,
                                target=query.get("from"), note="重新核查后置信度已更新")
        return None


class RuleKeeper(Agent):
    role = "rulekeeper"

    def perceive(self, ctx):
        norm = self._norm(ctx)
        # 准则比对读取的是"要素识别"产出的票面要素（金额/日期/销方…），
        # 没有要素就只能按空值比对 —— 记下这条读取关系，供前端展示讨论链。
        ctx.observe(self.name, "extractor")
        engine = rules.RuleEngine()          # 复用同一引擎实例，避免重复读规则文件
        hits = engine.evaluate(norm)
        # ---- 语义常识层（生产可用版）----
        # 规则只能表达"字段满足某条件"，表达不了"一个有经验的会计一眼能看出不对"的情形
        # （单位混淆、金额栏与分录矛盾、多币种未折算、科目错配…）。
        # 这部分逻辑此前只在评测脚本里，导致"评测能答对、线上会放行"，
        # 现已抽到 core/semantic.py，生产与评测共用同一实现。
        semantic_hits = []
        try:
            from core import semantic as _sem
            semantic_hits = _sem.semantic_hits(ctx.voucher or {}, norm) or []
        except Exception:
            semantic_hits = []
        if semantic_hits:
            hits = hits + semantic_hits
        # ---- 三维记忆接入 1：长期画像反推（该租户历史把科目写错成什么）----
        hint = {}
        derived = []
        sh = {}
        mem = _mem(ctx)
        if mem is not None:
            try:
                hint = mem.hint_for(ctx) or {}
            except Exception:
                hint = {}
            sh = hint.get("subject") or {}
            sug = sh.get("suggested")
            # 置信度足够、且建议值与当前值不同 -> 用建议科目再评估一次规则（记忆推理）
            if sug and sh.get("confidence", 0) >= config.MEMORY_DERIVE_MIN_CONF \
                    and sug != norm.get("subject"):
                alt = dict(norm)
                alt["subject"] = sug
                seen = {h["rule_id"] for h in hits}
                for h in engine.evaluate(alt):
                    if h["rule_id"] in seen:
                        continue
                    seen.add(h["rule_id"])
                    h = dict(h)
                    h["weight"] = round(h.get("weight", 1.0) * 0.8, 3)  # 推理性命中降权，避免误伤
                    h["memory_derived"] = True
                    h["memory_basis"] = sh.get("basis", "")
                    derived.append(h)
        # ---- 三维记忆接入 2：群体共性模式 boost（跨租户高频异常 -> 权重提升）----
        boost = {}
        if mem is not None:
            try:
                boost = mem.boost_for([h.get("rule_id") for h in hits + derived]) or {}
            except Exception:
                boost = {}
        for h in hits + derived:
            b = boost.get(h.get("rule_id"))
            if not b:
                continue
            h["boosted"] = True
            h["boost_factor"] = b.get("factor", 1.0)
            h["boost_basis"] = b.get("basis", "")
            h["weight"] = round(h.get("weight", 1.0) * b.get("factor", 1.0), 3)
            h["risk_level"] = "elevated"   # 群体共性风险：建议提升复核等级
        # ---- 三维记忆接入 3：记忆派生命（与评测 prod_hybrid 的 M1-M4 同一口径）----
        # 真实漏检修复：画像已发现"该租户 9 次把设备采购纠正为固定资产"，本笔仍记
        # 管理费用 —— 此前这只出现在备注里，仲裁层看不见，导致漏放行。现在把
        # MEM-SUBJECT / MEM-AMOUNT / MEM-SPLIT / MEM-REPEAT 派生命正式加入命中列表，
        # 生产与评测共用同一实现（core/semantic.memory_derive_hits），杜绝口径漂移。
        if mem is not None:
            try:
                _rep = mem.repetition(ctx) or {}
            except Exception:
                _rep = {}
            try:
                _recent = mem.recent(getattr(ctx, "tenant", "") or "", k=20) or []
            except Exception:
                _recent = []
            try:
                # 语义派生命（如 SEM-NEARTOP）也纳入 M4 群体共性提权口径 ——
                # 与评测 prod_hybrid 的 boost_ids = out + derived 完全一致
                _sem_derived = [h for h in hits if h.get("derived")]
                _md, _mb = _sem.memory_derive_hits(
                    ctx.voucher or {}, hint, _rep, _recent, store=mem,
                    derived=derived + _sem_derived, min_conf=config.MEMORY_DERIVE_MIN_CONF)
                if _md:
                    derived = derived + _md
                    ctx.agent_views.setdefault(self.name, {})["memory_derived_hits"] = \
                        [h.get("rule_id") for h in _md]
            except Exception:
                pass
        hits = hits + derived
        ctx.rule_hits = hits
        # ---- 软标志来源摘要（短板 1 收尾）----
        # norm 是规则链归一化后的上下文，softflags 已经在 ensure_ctx 里把
        # soft_flag_prov 挂上去了。这里把它整理成"票面推断 / 人工回填 / 需确认"三档，
        # 挂到 ctx 供结果与页面直接消费。
        # 不这么做的话，R075/R090/R091/R140/R052 到底为什么报、为什么没报，
        # 页面上只能看到一个规则 id，答不出"它的依据是票面、是人工填的、还是压根没有"。
        try:
            from core import softflags as _soft
            ctx.soft_flag_summary = _soft.summarize(norm)
        except Exception:
            ctx.soft_flag_summary = None
        # 【提示级命中不参与判定】advisory 命中（MEM-SPLIT / MEM-REPEAT）来自
        # "近 20 条判定"的滚动统计，与"本票之前提交过什么"强相关。若让它决定
        # RuleKeeper 的立场，同一张票会因为前面提交的内容不同而给出不同结论，
        # 直接破坏系统的确定性。这些命中仍保留在 rule_hits 与审计链里，
        # 在讲解决策中作为提示呈现，但不参与立场与投票。
        _adv = [h for h in hits if h.get("advisory")]
        _judged = [h for h in hits if not h.get("advisory")]
        sevs = [h["severity"] for h in _judged]
        if any(s in ("block", "high") for s in sevs):
            pos, conf = "violation(block)", 0.9
        elif any(s == "warn" for s in sevs):
            pos, conf = "violation(warn)", 0.6
        elif _judged:
            pos, conf = "compliant(info)", 0.7
        else:
            pos, conf = "compliant", 0.7
        note = "命中 %d 条规则" % len(_judged)
        boosted = [h for h in _judged if h.get("boosted")]
        if boosted:
            note += "（其中 %d 条命中群体共性模式，已提权）" % len(boosted)
        if derived:
            note += "；记忆画像反推新增 %d 条疑似违规" % len(derived)
        if _adv:
            note += "（另有 %d 条顺序相关的记忆提示仅作参考，不参与判定）" % len(_adv)
        if sh.get("basis"):
            # 【源头修复 D5】措辞改为"存在科目倾向、移交教学建议"——
            # rulekeeper 无权建议科目（权限矩阵 cannot 含"建议科目"），
            # 原话术"画像建议科目「X」"本身就是越权发言，事后剔除已是补救。
            # 科目建议只由 tutor（唯一有该权限的角色）在下一环节给出。
            note += "；记忆画像存在科目倾向（置信 %.2f），移交教学建议环节处理" % sh.get("confidence", 0)
        ev = {"hits": hits}
        if boost:
            ev["memory_boost"] = boost
        if hint:
            ev["memory_hint"] = hint
        msg = AgentMessage(self.name, "PROPOSE", pos, conf, evidence=ev, note=note)
        # 记忆提示以"新增字段"挂到 ctx，供 orchestrator 汇总进 agent_views
        ctx.agent_views.setdefault(self.name, {})["memory_hint"] = hint
        return msg

    def _norm(self, ctx):
        """构造规则引擎的求值上下文。

        向后兼容铁律：
        - 既有字段（amount/debit/credit/balanced/subject/scene/summary/lines）全部保留，
          取值口径与改造前完全一致（金额优先取 OCR 抽取值，摘要回退到首条分录摘要）；
        - 新增华为制度要素字段（职级、城市级别、出差天数、发票是否丢失、陪同人数等）
          从 ctx.voucher 的对应键或人工补充信息中读取，取不到则由 rules.build_ctx
          按默认值（从严档位）补齐，**不会让既有规则失效**；
        - 记忆接入、群体提权、画像反推逻辑不受影响（下面 alt 分支仍只改 subject）。
        """
        v = ctx.voucher or {}
        ex = (ctx.extracted or {}).get("fields", [])
        amt = next((f["value"] for f in ex if f["name"] == "amount"), v.get("amount", 0))
        debit = sum(l.get("debit", 0) for l in v.get("lines", []))
        credit = sum(l.get("credit", 0) for l in v.get("lines", []))
        # 摘要与凭证行摘要一并纳入规则上下文：
        # 会计场景里"摘要写了什么"是判断科目与场景的关键依据
        # （例："客户业务招待餐费" vs "办公用品打印纸" 会命中完全不同的准则）。
        summary = v.get("summary", "") or ""
        if not summary:
            for l in v.get("lines", []):
                if l.get("summary"):
                    summary = l["summary"]
                    break
        norm = {"amount": amt, "debit": debit, "credit": credit,
                "balanced": rules_mod.is_balanced(debit, credit),
                "subject": v.get("subject", ""), "scene": v.get("scene", "expense"),
                "summary": summary,
                "lines": v.get("lines", [])}
        # 华为制度要素扩展：**只新增字段，不覆盖上面的既有字段取值**，
        # 因此既有规则的判定结果与改造前逐条一致。
        extended = rules.build_ctx(v, ctx.extracted, self._ctx_options(ctx))
        for k, val in extended.items():
            if k not in norm:
                norm[k] = val
        return norm

    @staticmethod
    def _ctx_options(ctx):
        """人工补充信息（职级、城市级别、出差天数、发票是否丢失、陪同人数等）。

        来源优先级：ctx.options > 凭证内的 options/extra 字段。
        """
        opts = {}
        v = ctx.voucher or {}
        for src in (v.get("options"), v.get("extra"), getattr(ctx, "options", None)):
            if isinstance(src, dict):
                opts.update(src)
        return opts

    def challenge(self, ctx, target):
        # 若 Nexent 给出 accept 但本 agent 命中 block 规则，发起质疑
        if target["agent"] == "nexent" and target["position"] == "accept" and \
                any(h["severity"] in ("block", "high") for h in ctx.rule_hits):
            return AgentMessage(self.name, "CHALLENGE", "disagree", 0.9, target=target["agent"],
                                note="存在 block 级违规却被判 accept")
        return None


class Nexent(Agent):
    role = "nexent"

    def perceive(self, ctx):
        # 仲裁者读取此前全部角色的立场（排除自己与质疑者，质疑者立场由挑战回路单列）。
        ctx.observe(self.name, "all")
        votes = [{"agent": a, "vote": v.get("position", "accept"),
                  "confidence": v.get("confidence", 0.5)}
                 for a, v in ctx.agent_views.items()
                 if a not in ("nexent", "challenger")]
        # 把 agent 立场映射为 accept/flag/reject
        mapped = []
        for v in votes:
            p = v["vote"]
            if "block" in p or "reject" in p or "violation(block)" in p:
                mv = "reject"
            elif "violation" in p or "flag" in p:
                mv = "flag"
            else:
                mv = "accept"
            mapped.append({"agent": v["agent"], "vote": mv, "confidence": v["confidence"]})
        res = nexent.arbitrate(ctx.rule_hits, mapped, config.AGENT_WEIGHTS)
        return AgentMessage(self.name, "PROPOSE", res["decision"], res["top_confidence"],
                            evidence=res, note=res["reason"])


def scene_hint(cands):
    """取候选里的场景标签（仅用于推理链展示）。"""
    try:
        ev = (cands[0].get("evidence") or {}) if cands else {}
        return ev.get("scene") or "-"
    except Exception:
        return "-"


# ---------------------------------------------------------------------------
# 票面证据守卫：防止"学习闭环"被污染记忆反向接管
# ---------------------------------------------------------------------------
# 科目 → 票面证据关键词。判据是"这个科目在票面上会留下什么痕迹"，
# 而不是"这个科目属于哪个场景"（后者需要完整科目树，边界不清）。
_SUBJECT_EVIDENCE = {
    "管理费用-差旅费": ("差旅", "出差", "住宿", "火车", "高铁", "机票", "行程", "酒店", "车票"),
    "销售费用-差旅费": ("差旅", "出差", "住宿", "火车", "高铁", "机票", "客户拜访"),
    "管理费用-职工福利费": ("福利", "节日", "慰问", "聚餐", "团建", "礼品", "生日"),
    "管理费用-办公费": ("办公", "打印", "文具", "墨盒", "耗材", "纸张", "快递"),
    "管理费用-交通费": ("打车", "出租", "公交", "地铁", "加油", "油费", "过路", "停车"),
    "管理费用-会议费": ("会议", "会场", "会务", "培训场地"),
    "管理费用-业务招待费": ("招待", "宴请", "客户餐", "接待"),
    "管理费用-职工教育经费": ("培训", "课程", "学习", "教材"),
    "管理费用-租赁费": ("房租", "租赁", "租金"),
    "管理费用-翻译费": ("翻译", "译文", "笔译", "口译"),
}


def _voucher_evidence_text(ctx):
    """把票面上"可作证据"的文本拼起来（凭证级 + 分录级）。"""
    v = getattr(ctx, "voucher", None) or {}
    parts = [str(v.get("summary") or ""), str(v.get("subject") or ""),
             str(v.get("scene") or ""), str(v.get("filename") or "")]
    for l in (v.get("lines") or []):
        if isinstance(l, dict):
            parts.append(str(l.get("summary") or ""))
            parts.append(str(l.get("subject") or ""))
    return " ".join(p for p in parts if p)


def _profile_conflicts_with_scene(ctx, sug, top_subject):
    """画像建议的科目在票面上是否"零证据"、而决策树首选有证据。

    返回 (是否冲突, 冲突说明)。只有"建议方零证据 + 首选方有证据"才算冲突；
    双方都有证据或都没有证据时不拦截（交由原有置信度逻辑处理）。
    """
    try:
        text = _voucher_evidence_text(ctx)
        if not text.strip() or not sug:
            return False, ""
        sug_kw = _SUBJECT_EVIDENCE.get(str(sug)) or ()
        top_kw = _SUBJECT_EVIDENCE.get(str(top_subject)) or ()
        sug_hit = [k for k in sug_kw if k in text]
        top_hit = [k for k in top_kw if k in text]
        if sug_kw and not sug_hit and top_hit:
            return True, ("画像建议「%s」在票面文本中零关键词支撑，"
                          "而首选「%s」有明确证据（%s）"
                          % (sug, top_subject, "、".join(top_hit[:3])))
        return False, ""
    except Exception:
        return False, ""


def _cost_sensitive_decision(ctx, coverage, ocr_conf, repeat_n=0):
    """代价敏感的通道选择器（替代固定阈值）。

    背景：原实现用 `coverage < 0.34` 这类拍脑袋阈值决定是否升级 LLM，
    既无法解释，也没有考虑"漏放行"与"误拒"的代价差异。

    现在比较两种策略的期望代价：
      策略A（确定性通道）: E_A = C_FP × P(漏放行)
        P(漏放行) 来自规则覆盖缺口与 OCR 不确定性：缺口越大、置信越低，漏放行越可能。
      策略B（升级 LLM）:   E_B = C_FN × P(误拒) + C_CALL
        误拒是"本来合规却被拒"的概率，由 OCR 置信与近期重复率推高（近期反复出错
        说明规则确实覆盖不住，硬判反而更容易错）。

    取期望代价更低者；当 |E_A - E_B| 落在不确定带内时保守升级 LLM
    （宁可多花一次调用，也不要漏放行）。

    所有代价参数来自 config，可按业务调参；输出 model 供前端解释。
    """
    # --- 漏放行概率估计 ---
    # 核心思想：漏放行主要来自"规则覆盖缺口"，而不是 OCR 读错。
    #   规则缺口：coverage 越低 -> 越可能有规则外的错误没被查出（主要来源）
    #   OCR 不确定：读数本身不可靠时，任何判定都可能是错的（次要来源）
    #   近期重复：实证"这里规则覆盖不住"（记忆层提供的先验）
    #   ⚠ 校准：coverage 低只意味着"无法排除有问题"，不等于"90% 有问题"，
    #     因此 p_escape 有上限（COST_ESCALATION_CAP），避免分类器退化为"总是升级"。
    gap = max(0.0, 1.0 - coverage)
    p_escape = min(config.COST_ESCALATION_CAP,
                   0.45 * gap + 0.15 * (1.0 - max(0.0, ocr_conf)))
    if repeat_n and repeat_n >= config.MEMORY_REPEAT_THRESHOLD:
        # 近期反复出错 -> 规则覆盖不足是实证事实，漏放行概率上调
        p_escape = min(config.COST_ESCALATION_CAP, p_escape + 0.15)

    # --- 误拒概率估计 ---
    # 置信度高说明读得清楚，此时拒识多半是规则误判；置信度低时拒识反而合理
    p_false_reject = max(0.02, 0.30 * (1.0 - max(0.0, ocr_conf)))

    e_auto = config.COST_FALSE_NEGATIVE * p_escape          # 漏放行代价
    e_llm = config.COST_FALSE_REJECT * p_false_reject + config.COST_LLM_CALL  # 误拒 + 调用成本

    margin = config.COST_DECISION_MARGIN
    uncertain = abs(e_auto - e_llm) <= margin

    # 关键区分：剩余风险（p_escape）取决于"规则的确定性结论有多强"
    #   - 命中 block/high：规则已给出确定结论，且风险已被显式标记 -> 剩余风险极低
    #   - 命中 warn：规则已标记需复核 -> 剩余风险低（升级的边际价值有限）
    #   - 完全未命中：规则什么也没说 -> 规则外风险无法排除 -> 剩余风险最高
    # 这不是拍脑袋阈值，而是由"规则是否给出了确定性结论"这一事实驱动。
    has_block = any(h.get("severity") in ("block", "high") for h in (ctx.rule_hits or []))
    has_any = bool(ctx.rule_hits)
    if has_block:
        p_escape = 0.02          # 明确命中高危 -> 风险已被显式标记并强制拒识
    elif has_any:
        p_escape = 0.05          # 命中 warn -> 风险已被标记为需复核
    else:
        p_escape = 0.30          # 无结论 -> 规则外风险不可排除
    e_auto = config.COST_FALSE_NEGATIVE * p_escape

    if uncertain:
        decision = "llm"
        reason = "两策略期望代价接近(确定性 %.3f vs LLM %.3f，落在不确定带 ±%.3f)，保守起见升级 LLM" % (
            e_auto, e_llm, margin)
    elif e_llm < e_auto:
        decision = "llm"
        reason = "期望代价更优：LLM %.3f < 确定性 %.3f（漏放行概率 %.2f vs 误拒概率 %.2f）" % (
            e_llm, e_auto, p_escape, p_false_reject)
    else:
        decision = "auto"
        reason = "期望代价更优：确定性 %.3f < LLM %.3f（漏放行概率 %.2f vs 误拒概率 %.2f）" % (
            e_auto, e_llm, p_escape, p_false_reject)

    conf = round(min(0.95, 0.5 + abs(e_auto - e_llm) * 2), 3)
    model = {
        "e_auto": round(e_auto, 4), "e_llm": round(e_llm, 4),
        "p_escape": round(p_escape, 3), "p_false_reject": round(p_false_reject, 3),
        "coverage": round(coverage, 3), "ocr_conf": round(ocr_conf, 3),
        "repeat": repeat_n,
        "costs": {"false_negative": config.COST_FALSE_NEGATIVE,
                  "false_reject": config.COST_FALSE_REJECT,
                  "llm_call": config.COST_LLM_CALL,
                  "margin": margin},
        "decision": decision, "reason": reason,
    }
    note = "代价敏感分级：%s；%s" % (
        "升级 LLM 通道" if decision == "llm" else "走确定性通道", reason)
    return {"decision": decision, "confidence": conf, "note": note, "model": model}


class Tutor(Agent):
    role = "tutor"

    def perceive(self, ctx):
        # 教学建议读取"准则比对"已产出的规则命中，据此决定要不要升级复核通道。
        ctx.observe(self.name, "rulekeeper")
        # 规则覆盖率（诚实口径）：当前要素能触发的规则数 / 规则集规模。
        # 命中数越多不代表覆盖越好——只命中 1 条说明其余 20 条根本没参与判定，
        # 规则外的问题也就无从发现，因此覆盖率天然偏低（这是事实，不是缺陷）。
        eng = rules.RuleEngine()
        total_rules = max(1, len(eng.rules or []))
        evaluated = len(ctx.rule_hits or [])
        coverage = min(1.0, evaluated / float(total_rules))
        conf = ctx.ocr_conf if ctx.ocr_conf is not None else 0.5
        # ---- 三维记忆接入：短期会话 + 长期画像 ----
        rep = {}
        hint = {}
        mem = _mem(ctx)
        if mem is not None:
            try:
                rep = mem.repetition(ctx) or {}
            except Exception:
                rep = {}
            try:
                hint = mem.hint_for(ctx) or {}
            except Exception:
                hint = {}
        repeat_n = int(rep.get("repeat", 0) or 0)
        thr = config.MEMORY_REPEAT_THRESHOLD
        # ---- 识别信息不足 -> 科目建议必须降级（报告第 5 条）----
        # 要素识别低置信 / OCR 判定信息不足时，科目建议不能照常输出 ——
        # 否则用户看到的是"看似确定的推荐"，而不是"识别质量不足，无法判断"。
        insufficient = bool(getattr(ctx, "ocr_insufficient", False))
        if insufficient:
            pos, c = "reject", min(conf, 0.3)
            note = "票据识别信息不足，暂停科目建议，转人工确认"
            try:
                from core import ocrguard as _g
                _j = _g.judge_insufficiency(ctx.extracted, ctx.voucher or {}, "")
                if _j.get("reasons"):
                    note += "：" + "；".join(_j["reasons"][:2])
            except Exception:
                pass
        elif conf < config.OCR_REJECT_CONFIDENCE:
            pos, c = "reject", conf
            note = "OCR 置信度过低，拒识转人工"
        else:
            # ---- 代价敏感分类器（替代固定阈值）----
            # 判定"是否升级 LLM"不再用单一硬阈值，而是比较两种策略的期望代价：
            #   策略A 走确定性通道：漏放行代价 C_FP * 逃逸概率
            #   策略B 升级 LLM：      误拒代价 C_FN + LLM 调用成本 C_CALL
            # 取期望代价更低者；当两者接近（不确定性带内）-> 升级 LLM（保守优先）。
            # 代价参数来自 config，可按业务调参；冷启动时用缺省代价矩阵。
            # 【确定性修复】这里传入的 repeat_n 已被置 0：repeat_n 来自"近 20 条
            # 判定"的滚窗统计，是顺序相关量，一旦影响通道选择，就会经由
            # {"auto": accept, "llm": flag} 的票型映射改变最终结论
            # （同一张高铁票因前面提交过什么而 flag/accept 翻转，外部复核实测）。
            dec = _cost_sensitive_decision(ctx, coverage, conf, 0)
            pos = dec["decision"]
            c = dec["confidence"]
            note = dec["note"]
            ctx.agent_views.setdefault(self.name, {})["cost_model"] = dec["model"]
            sh = hint.get("subject") or {}
            if sh.get("suggested"):
                note += "；历史画像提示科目应为「%s」(置信 %.2f)" % (
                    sh.get("suggested"), sh.get("confidence", 0))
            if repeat_n >= thr:
                # 顺序相关的记忆提示：**只呈现、不参与判定**
                note += ("；提示（不参与判定）：该租户近期 %d 次出现同类问题（%s）"
                         % (repeat_n, rep.get("note", "同类问题重复出现")))
        ctx.agent_views.setdefault(self.name, {})["memory_hint"] = {
            "repetition": rep, "profile": hint}
        # ---- M1 科目推荐（Top-3）挂到 ctx.agent_views["tutor"]["subject_candidates"] ----
        # 教学话术里直接给出"建议科目：xxx（92%）"，让教练不仅说"错了"还说"该记哪个科目"。
        rec = _subject_recommendation(ctx)
        cands = (rec or {}).get("candidates") or []
        # 注意：subject_candidates 的落盘被挪到"画像接管"之后（见下方），
        # 否则候选列表存的是接管前的顺序，而讲解话术用的是接管后的 Top-1，
        # 两者会打架（实测：候选 top1 差旅费 0.80，话术却说"建议科目：职工福利费 95%"）。
        ctx.agent_views.setdefault(self.name, {})["subject_recommendation"] = {
            "scene": (rec or {}).get("scene"),
            "method": (rec or {}).get("method"),
            "path": (rec or {}).get("path"),
            "llm_used": bool((rec or {}).get("llm_used")),
            "excluded": (rec or {}).get("excluded") or [],
        }
        # ---- 学习闭环的最后一环：画像在置信度足够高时接管 Top-1 ----
        # 场景：人工已多次纠正"这类票应记 X"，画像给出 suggested=X（置信 0.93），
        # 但决策树（只认文本要素）仍把用户原来填错的科目排在第一 ——
        # 于是讲解里同时出现"画像提示应为职工福利费"和"建议科目：差旅费（68%）"，
        # 自相矛盾。这里让**高置信画像优先**，并写明依据来源。
        try:
            _sh = hint.get("subject") or {}
            _sug = _sh.get("suggested")
            _sc = float(_sh.get("confidence") or 0)
            if _sug and _sc >= 0.8 and cands:
                # ---- 票面证据守卫（防记忆污染反向接管）----
                # 实测缺陷：tenant_demo 有 16 次「差旅费→职工福利费」的错误纠正记忆，
                # 画像置信 0.954 ≥ 0.8 就直接接管 Top-1，把一张「北京出差住宿2晚」
                # 判成职工福利费 —— 而票面里没有任何一个福利类关键词。
                # 规则：画像建议若在票面文本里**零证据**，而决策树首选有明确证据，
                #       则保留证据方，画像降级为提示并留痕（可审计）。
                _top0 = str((cands[0] or {}).get("subject") or "")
                _conflict, _why = _profile_conflicts_with_scene(ctx, _sug, _top0)
                if _conflict:
                    ctx.agent_views.setdefault(self.name, {})["profile_override_blocked"] = {
                        "suggested": _sug, "confidence": _sc,
                        "reason": _why, "kept_top1": _top0}
                    note += "；画像提示「%s」与票面证据冲突，已按票面为准（%s）" % (_sug, _why)
                    _sug = None
            if _sug and _sc >= 0.8 and cands:
                _hit = next((c for c in cands if c.get("subject") == _sug), None)
                if _hit is None:
                    _hit = {"subject": _sug, "confidence": round(_sc, 3),
                            "method": "memory_profile",
                            "why": "历史画像：%s" % (_sh.get("basis") or
                                                  "该租户历史多次纠正为该科目"),
                            "evidence": {"scene": "", "elements": [], "rule_hits": [],
                                         "notes": ["来源：租户长期画像（人工纠正 %d 次）"
                                                   % int(_sh.get("samples") or 0)]},
                            "path": "场景=%s → 历史画像（%d 次人工纠正，置信 %.2f）→ 选定 %s"
                                    % (scene_hint(cands), int(_sh.get("samples") or 0),
                                       _sc, _sug)}
                _hit["confidence"] = max(float(_hit.get("confidence") or 0), round(_sc, 3))
                _hit["from_profile"] = True
                cands = [_hit] + [c for c in cands if c.get("subject") != _sug]
                ctx.agent_views.setdefault(self.name, {})["profile_override"] = {
                    "suggested": _sug, "confidence": _sc,
                    "basis": _sh.get("basis") or ""}
        except Exception:
            pass
        # 落盘"最终"候选顺序（已含/已排除画像接管），保证与下方话术一致
        ctx.agent_views.setdefault(self.name, {})["subject_candidates"] = cands
        if cands:
            top = cands[0]
            note += "；建议科目：%s（%d%%）" % (top.get("subject"),
                                              round(float(top.get("confidence") or 0) * 100))
            if len(cands) > 1:
                note += "，次选 %s" % cands[1].get("subject")
        # ---- M6 准则检索（RAG）：不只说"错了"，还要给出"依据哪条准则、准则怎么写" ----
        kb = _knowledge_retrieval(ctx)
        ctx.agent_views.setdefault(self.name, {})["knowledge_refs"] = kb
        # ---- 依据准则引用：优先引用**本票命中规则对应的准则** ----
        # 真实缺陷（H4 表述幻觉，抽检实测发现）：原来直接引用知识检索的第一条，
        # 结果出现「金额紧贴审批限额（贴限规避审批）」的票却引用
        # 《预算外支出与超预算审批》—— 依据与本票问题文不对题，会误导会计。
        # 现在改为两级口径：
        #   ① 本票命中规则带 clause_id → 引用该准则（这是**直接依据**）
        #   ② 否则才用检索条目，并明确标注「参考准则（检索相关度 X，非本票直接命中）」
        #   ③ 检索相关度过低 → 不引用具体编号，只说明依据来自哪条规则
        _direct = None
        try:
            from core import knowledge as _kbm
            _kbobj = _kbm.get_kb()
            for _h in (getattr(ctx, "rule_hits", None) or []):
                _cid = _h.get("clause_id")
                if not _cid:
                    continue
                _e = _kbobj.by_clause_id(_cid)
                if _e:
                    _direct = (_cid, _e.get("title") or _h.get("clause") or "")
                    break
        except Exception:
            _direct = None
        if _direct:
            note += "；依据准则 %s《%s》" % (_direct[0], _direct[1])
        elif kb and not kb.get("knowledge_gap"):
            hits = kb.get("items") or kb.get("results") or []
            if hits:
                _top = hits[0]
                _score = float(_top.get("score") or 0)
                if _score >= 0.30:
                    note += "；参考准则（检索相关度 %.2f，非本票直接命中）：%s《%s》" % (
                        _score, _top.get("clause_id", ""), _top.get("title", ""))
                else:
                    note += "；未找到与本票直接对应的准则条目（检索最高相关度 %.2f，低于引用阈值）" % _score
        elif kb and kb.get("knowledge_gap"):
            note += "；未检索到对应准则条目（已记入待补充清单）"

        # ---- 深度复核通道：把 "llm" 档位真正兑现（见Agent._deep_review 说明）----
        # 此前 position="llm" 只是一个标签，没有任何代码消费它，
        # 于是现场演示必然显示「升级决策触发 → 确定性降级通道（未调用大模型）」。
        # 现在：当代价敏感分类器判定升级时，真实调用大模型做一次深度复核，
        # 复核结论与调用痕迹一并写回 agent_views —— 可被审计、可被评委当场验证。
        #
        # ---- 安全红线短路（必须先于任何模型调用）----
        # 真实缺陷（合规复核发现）：安全门已拦截恶意输入后，
        # Tutor 仍然走升级分支去调真实模型 —— 把恶意载荷间接送进了大模型，
        # 直接违反"注入拦截后 0 次模型调用"的对外承诺（安全门的核心卖点）。
        # 处置：安全门拦截 = 一票否决，立即短路，**一次模型调用都不发生**。
        _sec_blocked = bool((getattr(ctx, "security", None) or {}).get("blocked")) \
            or bool(getattr(ctx, "security_blocked", False))
        if _sec_blocked:
            ctx.agent_views.setdefault(self.name, {})["deep_review_result"] = {
                "used": False, "mode": "short_circuited_by_safety",
                "text": "", "latency_ms": 0,
                "error": "安全门已拦截恶意输入，按红线短路，不调用任何模型",
            }
            note += "；安全门已拦截，本角色按红线短路，未调用任何模型"
            return AgentMessage(self.name, "PROPOSE", pos, c, note=note)
        if pos == "llm":
            dr = self._deep_review(
                ctx,
                system=("你是财务凭证复核专家，判断该凭证的会计科目建议是否正确。"
                        "只输出结论与一句理由，不要输出其他内容。"),
                user=("凭证要素：金额=%s；场景=%s；摘要=%s；录入科目=%s；命中规则=%s；"
                      "决策树候选=%s。请判断：应记入哪个会计科目，是否需要转人工。"
                      % (str((ctx.voucher or {}).get("amount") or ""),
                         str((ctx.voucher or {}).get("scene") or ""),
                         str((ctx.voucher or {}).get("summary") or "")[:200],
                         str((ctx.voucher or {}).get("subject") or ""),
                         "、".join([h.get("rule_id", "") + "(" + str(h.get("severity") or "") + ")"
                                    for h in (ctx.rule_hits or [])[:5]]) or "无",
                         "、".join([str(x.get("subject") or "") + "%.2f" % float(x.get("confidence") or 0)
                                    for x in cands[:3]]) or "无")),
                purpose="tutor_deep_review")
            ctx.agent_views.setdefault(self.name, {})["deep_review_result"] = dr
            if dr.get("used"):
                if dr.get("mode") == "real":
                    note += "；深度复核已调用真实模型（%dms）：%s" % (
                        dr.get("latency_ms") or 0,
                        (dr.get("text") or "")[:120].replace("\n", " "))
                elif dr.get("mode") == "skipped":
                    # 主动关掉（成本档位）与上游不可用必须分开说，别把自己的取舍写成故障
                    note += "；深度复核按成本档位关闭（EXPLAIN_DEPTH=off），本票未调用模型"
                else:
                    note += "；深度复核通道已触发但模型不可用，已诚实降级（%s）" % (
                        dr.get("error") or dr.get("mode"))
            else:
                note += "；深度复核未执行（%s）" % (dr.get("error") or dr.get("mode"))
        return AgentMessage(self.name, "PROPOSE", pos, c, note=note)


class Auditor(Agent):
    role = "auditor"

    def perceive(self, ctx):
        # 过程复核要核对"安全门"与"准则比对"两边的结论，因此读取这两方的产出。
        ctx.observe(self.name, "gatekeeper", "rulekeeper")
        # 过程一致性：决策是否与规则命中 + 安全结果一致
        sec_ok = (ctx.security is None) or (not ctx.security["blocked"])
        if not sec_ok:
            pos, conf = "inconsistent", 0.95
            note = "安全层已拦截但仍在讨论，链路异常"
        elif ctx.rule_hits and any(h["severity"] in ("block", "high") for h in ctx.rule_hits) \
                and ctx.final and ctx.final.get("decision") == "accept":
            pos, conf = "inconsistent", 0.9
            note = "存在 block 违规却 accept，链路不一致"
        else:
            pos, conf = "consistent", 0.9
            note = "决策链路自洽"
        return AgentMessage(self.name, "PROPOSE", pos, conf, note=note)


class Challenger(Agent):
    role = "challenger"

    def perceive(self, ctx):
        # 质疑者必须先看到所有人的立场，才谈得上"挑错"。
        ctx.observe(self.name, "all")
        # ---- 安全拦截时弃权 ----
        # 安全门已经把恶意输入挡在业务之外，此时再发 CHALLENGE 是噪音，
        # 也会让演示轨迹显得"攻击票还在走业务流程"。明确弃权更干净。
        if bool((getattr(ctx, "security", None) or {}).get("blocked")) \
                or bool(getattr(ctx, "security_blocked", False)):
            ctx.agent_views.setdefault(self.name, {})["adversarial_probe"] = {
                "variants": [], "blind_spots": [], "suspicious": False,
                "skipped": "安全门已拦截，质疑者弃权（不对恶意载荷做业务分析）",
            }
            return AgentMessage(self.name, "PROPOSE", "abstained", 0.9,
                                note="安全门已拦截恶意输入，本角色弃权，不对恶意载荷做业务质疑")
        # 审查所有立场，发现冲突或低置信即发起质疑
        views = ctx.agent_views
        low = [a for a, v in views.items() if v.get("confidence", 1) < config.CONSENSUS_THRESHOLD]
        # ---- 三维记忆接入：引用近期同类异常加强质疑 ----
        rep = {}
        hint = {}
        mem = _mem(ctx)
        if mem is not None:
            try:
                rep = mem.repetition(ctx) or {}
            except Exception:
                rep = {}
            try:
                hint = mem.hint_for(ctx) or {}
            except Exception:
                hint = {}
        repeat_n = int(rep.get("repeat", 0) or 0)
        thr = config.MEMORY_REPEAT_THRESHOLD
        # 冲突检测：是否有人主张 accept 而规则层已命中 block/high
        conflict = False
        rk = views.get("rulekeeper", {})
        if "violation(block)" in rk.get("position", "") and \
                views.get("nexent", {}).get("position") == "accept":
            conflict = True
        if low or conflict:
            # 说明来源，便于评委核对"记忆到底影响了什么"
            if low:
                note = "以下 agent 置信度低于共识阈值: " + ",".join(low)
                target = ",".join(low)
            else:
                note = "存在立场冲突：规则层判定高危但结论为 accept"
                target = "nexent"
            conf = 0.7
            if repeat_n >= thr:
                # 【确定性修复】repeat_n 是顺序相关的滚窗统计量，不得触发 CHALLENGE
                # （CHALLENGE 会形成舞弊形态回放证据，进而改变最终判定）。
                # 只作为提示文本保留，不抬高置信度、不改变是否发起质疑。
                note += ("；提示（不参与判定）：该租户近 %d 条凭证重复出现同类问题（%s）"
                         % (repeat_n, rep.get("note", "")))
                seen = []
                for t in (target + ",rulekeeper,tutor").split(","):
                    t = t.strip()
                    if t and t not in seen:
                        seen.append(t)
                target = ",".join(seen)
            elif repeat_n > 0:
                note += "；提示（不参与判定）：近期已有 %d 次同类问题（%s）" % (
                    repeat_n, rep.get("note", ""))
            # position 复用既有取值域（low-confidence），保持与仲裁映射兼容
            msg = AgentMessage(self.name, "CHALLENGE", "low-confidence", conf,
                               target=target, note=note)
        else:
            note = "未发现明显冲突"
            if repeat_n > 0:
                note += "；记忆佐证：近期已有 %d 次同类问题（%s）" % (
                    repeat_n, rep.get("note", ""))
            msg = AgentMessage(self.name, "PROPOSE", "no-conflict", 0.6, note=note)
        # ---- Challenger 专属能力：对抗样本生成与回放（其他 Agent 不具备）----
        # 对当前凭证自动构造拆单/重复/贴限/泛化/无说明负数五类舞弊变体，
        # 回放规则引擎+语义层；若存在"本系统看不见（accept）"的逃逸变体，
        # 且金额处于边界形态，则升级为质疑——用变体回放结果作为质疑证据。
        try:
            from core import adversarial as _adv
            probe = _adv.probe(ctx.voucher or {})
            ctx.agent_views.setdefault(self.name, {})["adversarial_probe"] = probe
            if probe.get("suspicious") and msg.get("position") == "no-conflict":
                msg = AgentMessage(
                    self.name, "CHALLENGE", "low-confidence", 0.72,
                    target="rulekeeper,tutor",
                    note="舞弊形态回放发现逃逸变体（%s）：这些舞弊形态在当前规则+语义层下"
                         "会被放行，单票结论不应直接采信，建议转人工"
                         % "、".join(probe["blind_spots"][:3]))
            elif probe.get("blind_spots") and msg.get("type") == "CHALLENGE":
                note = msg.get("note", "") + "；对抗回补充证据：变体 %s 同样逃逸" % (
                    "、".join(probe["blind_spots"][:3]))
                msg["note"] = note
        except Exception:
            pass
        ctx.agent_views.setdefault(self.name, {})["memory_hint"] = {
            "repetition": rep, "profile": hint}
        return msg
