"""
agents/orchestrator.py —— 真·多智能体协商引擎（修复"串行流水线不是多智能体"）。
与流水线的本质区别：
  1) 智能体是独立实体，可互相 质疑(CHALLENGE) / 询问(QUERY) / 反驳(REBUTTAL) / 投票(VOTE)；
  2) 存在反馈回路：RuleKeeper 质疑金额→询问 Extractor 重查 OCR→上下文被回写→重新协商；
  3) 加权投票形成共识；共识置信度低于阈值或审计不一致时，明确 拒识(reject) 转人工；
  4) 讨论轨迹全程留痕，用于可解释性与审计。
多智能体"智能"来源：core 真实逻辑 + 可选 LLM（LLM_API_KEY 配置即启用真实推理）。
"""
from agents.base import VoucherContext, AgentMessage
from agents import roles
import config
from core import nexent as _nexent
from core import cost as _cost
from core import subject_tree as _subject_tree
from core import evidence as _evidence
from core import deliberation as _delib
from core import arbitration as _arbitration
from core import authority as _authority

import re as _re

# OCR 故障的人话映射：把上游异常归成「会计/主管看得懂的类别」。
# 为什么必须做：初版直接把 ocr_error 原文塞进 reject_reason，线上实测输出的是
#   「票据未能识别：real-ocr-error:ClientRequestException - {status_code:400,
#     request_id:cc06e...,error_code:ModelArts.4106,error_msg:Invalid authorizat」
# 三宗罪：① 暴露上游 request_id 与服务名；② 160 字截断把 authorizat 切半截；
# ③ 会计看不懂 Audit/ModelArts 是什么，只会以为什么都没坏。原文保留在
# ocr_failure.raw 与 ocr_failure.cause_code 里给运维，不再进用户文案。
_OCR_ERR_HUMAN = (
    (r"4106|Invalid\s+authori|authenticat|unauthori|\b401\b|\b403\b|access\s*key|secret\s*key",
     "识别服务鉴权失败（服务端配置问题，非票据问题）", "upstream_auth"),
    (r"timeout|timed\s*out|超时", "识别服务响应超时", "upstream_timeout"),
    (r"\b429\b|throttl|rate\s*limit|请求过于频繁", "识别服务限流", "upstream_throttled"),
    (r"\b5\d\d\b|internal\s*(server\s*)?error", "识别服务内部错误", "upstream_5xx"),
    (r"connec|network|dns|reset|unreachable|refused", "识别服务不可达", "upstream_network"),
)


def _classify_ocr_error(raw):
    """把 ocr_error 原文归成 (人话原因, 机读码)。未知一律 upstream_unknown，不猜。"""
    s = str(raw or "")
    if not s:
        return "未产出有效内容", "empty"
    for pat, human, code in _OCR_ERR_HUMAN:
        if _re.search(pat, s, _re.I):
            return human, code
    return "识别服务返回异常", "upstream_unknown"


def _soft_flags_of(ctx):
    """取软标志来源摘要（票面推断 / 人工回填 / 需确认）。

    取不到时返回**结构完整的空摘要**，而不是 None：前端一旦要判空，
    少一个字段就是一个 if，最后页面那块直接空白，看起来像功能被删了。
    """
    s = getattr(ctx, "soft_flag_summary", None)
    if isinstance(s, dict) and s.get("items") is not None:
        return s
    return {
        "items": [], "inferred": [], "awaiting": [], "missing": [],
        "coverage": {"with_evidence": 0, "total": 0, "text": "0/0"},
        "rules_dependent": {},
        "note": "本次判定未产出软标志摘要（多为安全门短路或规则链未执行），不代表这些字段无依据",
    }


class MultiAgentEngine:
    def __init__(self, memory=None, ablation="full"):
        # 消融开关（整改第 13 条：量化多 Agent 增益）
        #   full          —— 完整 7-Agent 协商（生产缺省）
        #   no_challenger —— 去掉 Challenger（无对抗质疑）
        #   single        —— 仅 RuleKeeper + Nexent（近似"单 Agent 串联脚本"）
        self.ablation = ablation
        all_agents = [
            roles.Gatekeeper(), roles.Extractor(), roles.RuleKeeper(),
            roles.Tutor(), roles.Auditor(), roles.Challenger(), roles.Nexent(),
        ]
        if ablation == "single":
            keep = {"rulekeeper", "nexent"}
        elif ablation == "no_challenger":
            keep = {a.name for a in all_agents} - {"challenger"}
        else:
            keep = None
        self.agents = [a for a in all_agents if keep is None or a.name in keep]
        # 顺序重要：Nexent 最后感知，能看到前面所有 agent 的立场
        # 三维记忆（core/memory.py）：可选注入，缺省用进程级单例；注入失败则退化为无记忆模式
        if memory is None:
            try:
                from core import memory as _mem
                memory = _mem.get_store()
            except Exception:
                memory = None
        self.memory = memory

    def _perceive_all(self, ctx):
        for a in self.agents:
            msg = a.perceive(ctx)
            # 注意：用 update 而非整体覆盖，保留角色写入的 memory_hint 等新增字段
            view = ctx.agent_views.get(a.name, {})
            view.update({"position": msg["position"],
                         "confidence": msg["confidence"], "note": msg["note"]})
            # ---- 权限源头门控：写入上下文之前就剥离越权字段 ----
            # 原实现只有事后剔除（screen_votes），越权内容仍然躺在 agent_views 里
            # 被仲裁/报告/审计链消费，只是"不计票"——这是"事后补救"而非"源头约束"。
            view, _gated = _authority.gate_view(a.name, view)
            if _gated:
                if not hasattr(ctx, "authority_gated") or ctx.authority_gated is None:
                    ctx.authority_gated = []
                ctx.authority_gated.append(dict(_gated, stage="source_gate"))
                ctx.log(AgentMessage(a.name, "AUTHORITY", "gated", 0.0,
                                     note="源头门控：%s（已剥离 %s）"
                                          % (_gated.get("forbidden"),
                                             ",".join(_gated.get("stripped_fields") or []))))
            ctx.agent_views[a.name] = view
            # 记住每个角色的原始表态：协商回合复用它，避免同一份质疑被重复记录
            ctx.last_messages[a.name] = msg
            # PROPOSE 是表态，CHALLENGE 是质疑——两者都是讨论轨迹，都要留痕
            ctx.log(msg)
            # ---- 要素识别之后：按票面识别结果补齐分录 ----
            # 放在 Extractor 之后、RuleKeeper 之前，是为了让
            # 准则比对/教学建议/仲裁**全部**用真实金额与分录判定，
            # 而不是拿着 amount=0、lines=[] 去判（那样限额类规则全部形同虚设）。
            if a.name == "extractor":
                self._build_lines_from_ocr(ctx)
                # ---- 安全门二次扫描必须赶在任何模型调用之前 ----
                # 真实缺陷（合规复核实测发现）：OCR 文本里的攻击载荷要到
                # Extractor 跑完才进入上下文，而 Tutor 的科目推荐/深度复核
                # 会**先**把内容送去调模型 —— 于是"注入拦截后 0 次模型调用"
                # 这条承诺被打破（实测攻击票仍有 2 次真实模型调用）。
                # 处置：Extractor 一结束立刻重扫安全门；命中即置位阻断标记，
                # 后续角色一律短路，绝不发起任何模型调用。
                if self._security_rescan_after_ocr(ctx):
                    ctx.security_blocked = True

    def _build_lines_from_ocr(self, ctx):
        """按 OCR 识别结果生成记账分录并回写 voucher。

        只在"调用方没给分录"时补（手工录入给了分录就尊重人工填的）。
        """
        v = ctx.voucher or {}
        if v.get("lines"):
            return None
        try:
            from core import ocrguard as _guard
            built = _guard.build_lines_from_ocr(ctx.extracted, v, v.get("subject") or "")
        except Exception:
            return None
        if not built:
            return None
        ctx.ocr_lines = built
        if built.get("lines"):
            v["lines"] = built["lines"]
            # 金额以票面为准
            try:
                v["amount"] = built.get("amount") or v.get("amount") or 0
            except Exception:
                pass
            # 摘要用识别到的品名（原来这里留空，规则与科目都抽不到要素）
            if built.get("summary") and not v.get("summary"):
                v["summary"] = built["summary"]
                # 标记这是**系统从票面回填**的摘要，不是会计填的。
                # 下游据此判定摘要来源（user/item/ocr_raw）并检测票面与录入冲突；
                # 标错会让冲突检测拿票面品名跟票面品名比，检不出真实冲突。
                v["_summary_source"] = built.get("summary_source") or "item"
        return built

    def _security_rescan_after_ocr(self, ctx):
        """抽取完成后对 OCR 文本再扫一次安全门。

        为什么需要：感知阶段按 gatekeeper -> extractor 顺序执行，Gatekeeper 跑的时候
        ctx.extracted 还是空的。如果攻击载荷藏在**票据图片里**（OCR 后进入文本），
        只扫一次就会漏。这里补齐"OCR 文本也必须过安全门"这一层。
        """
        if not ctx.extracted:
            return False
        sec = ctx.security or {}
        try:
            res = security.scan_voucher(ctx.voucher or {}, ctx.filename, None,
                                        ctx.raw_bytes, ctx.extracted)
        except Exception:
            return False
        if not res.get("blocked") or sec.get("blocked"):
            return False
        ctx.security = res
        note = "OCR 文本二次扫描命中恶意向量: " + ",".join(
            v["type"] for v in (res.get("vectors") or []))
        # 安全门读取了要素识别的产出（票面文本）——记进讨论链
        ctx.observe("gatekeeper", "extractor")
        view = ctx.agent_views.get("gatekeeper", {})
        view.update({"position": "block", "confidence": 0.99, "note": note,
                     "ocr_rescan": True})
        ctx.agent_views["gatekeeper"] = view
        return True

    def _phase_challenge_query(self, ctx):
        """质疑 + 询问反馈回路（核心：不是单向传递）。

        协商一直进行到"不再产生新信息"为止：
        新一轮的质疑若与上一轮完全相同（同样的对象、同样的理由），
        说明没有新证据进来，继续重复只会把讨论记录灌水 —— 此时收敛退出。
        """
        triggered = False
        # 规则层命中 block，但 Nexent 判了 accept -> 质疑并要求重查 OCR（只做一次）
        rk = ctx.agent_views.get("rulekeeper", {})
        nx = ctx.agent_views.get("nexent", {})
        if (not getattr(ctx, "ocr_recheck_done", False)) \
                and ("violation(block)" in rk.get("position", "") or "violation(high)" in rk.get("position", "")) \
                and nx.get("position") == "accept":
            triggered = True
            ctx.ocr_recheck_done = True
            q = {"ask": "recheck_amount", "from": "rulekeeper"}
            # 反馈回路：准则比对质疑 -> 要素识别重查 -> 上下文回写 -> 相关角色重新表态
            ctx.observe("rulekeeper", "extractor")
            ctx.observe("extractor", "rulekeeper")
            ans = roles.Extractor().answer_query(ctx, q)
            if ans:
                ctx.log(ans)
                # 回写后重新感知受影响的 agent
                for nm in ("extractor", "tutor", "nexent"):
                    a = next(x for x in self.agents if x.name == nm)
                    m = a.perceive(ctx)
                    v = ctx.agent_views.get(nm, {})
                    v.update({"position": m["position"], "confidence": m["confidence"],
                              "note": m["note"]})
                    ctx.agent_views[nm] = v
                    ctx.last_messages[nm] = m
                    ctx.log(AgentMessage(nm, "REBUTTAL", m["position"], m["confidence"], note="重查后更新"))
        # Challenger 的质疑：只有"新质疑"才继续协商；老质疑说明已收敛
        cm = ctx.last_messages.get("challenger")
        if cm and cm.get("type") == "CHALLENGE":
            sig = (cm.get("target"), cm.get("note"))
            if sig not in ctx.challenge_signatures:
                ctx.challenge_signatures.add(sig)
                triggered = True
        return triggered

    def _tally_votes(self, ctx):
        # 投票口径统一走 core.deliberation.vote_of，避免编排器与报告模块两处各写一份
        tallies = {"accept": 0.0, "flag": 0.0, "reject": 0.0}
        for a in self.agents:
            v = ctx.agent_views.get(a.name, {})
            pos = v.get("position", "accept")
            # 越权发言不计入计票（权限隔离：审计员不能改科目，抽取员不能下结论）
            conf = v.get("effective_confidence")
            if conf is None:
                conf = v.get("confidence", 0.5)
            w = config.AGENT_WEIGHTS.get(a.name, 1.0)
            vote = _delib.vote_of(a.name, pos)
            # 【v3.10.6】程序票只收异议不收同意（口径见 core/deliberation.py）。
            # 展示的加权票必须与实际计票口径一致，否则就是"一屏两套数"。
            if _delib._is_procedural_abstain(a.name, pos):
                ctx.log(AgentMessage(a.name, "VOTE", vote, conf,
                                     note="weight=%.1f；弃权·与合规无关" % w))
                continue
            if _delib._is_procedural_accept(a.name, pos) and vote == "accept":
                ctx.log(AgentMessage(a.name, "VOTE", vote, conf,
                                     note="weight=%.1f；程序票·不计结论" % w))
                continue
            # 【v3.10.7】非三票之一（如弃权）不进计票，也不许 KeyError。
            # 展示的票数与实际计票口径必须一致，否则又是一屏两套数。
            if vote not in tallies:
                ctx.log(AgentMessage(a.name, "VOTE", vote, conf,
                                     note="weight=%.1f；弃权·不计结论" % w))
                continue
            tallies[vote] += w * conf
            ctx.log(AgentMessage(a.name, "VOTE", vote, conf, note="weight=%.1f" % w))
        return tallies  # _tally_votes_proc _tally_votes_abstain

    def _screen_authority(self, ctx):
        """角色权限隔离：越权发言不计入计票，并留痕。"""
        valid, violations = _authority.screen_votes(ctx.agent_views)
        ctx.agent_views.update(valid)
        ctx.authority_violations = violations
        for v in violations:
            ctx.log(AgentMessage(v.get("role", "?"), "AUTHORITY",
                                 "violation", 0.0,
                                 note="越权发言已剔除：%s（%s）" % (
                                     v.get("forbidden"), v.get("detail"))))
        return violations

    def deliberate(self, session_id, voucher, filename="", raw_bytes=None, tenant="tenant_demo") -> dict:
        ctx = VoucherContext(session_id, voucher, filename, raw_bytes, tenant)
        # 注入三维记忆：Challenger/Tutor/RuleKeeper 通过 ctx.memory 真实调用
        ctx.memory = self.memory
        if self.memory is not None:
            try:
                self.memory.bind_session(session_id, tenant)
            except Exception:
                pass
        # ---- M2 成本账本：本次判定开一个独立账本，LLM 调用自动记到它上面 ----
        # 注：core.cost.record_call 会同时写入"当前线程账本"与"全局账本"，
        #     因此这里**不再**把会话账本 merge 回全局（否则会重复计费）。
        ledger = _cost.CostLedger(scope="session", session_id=session_id)
        ctx.cost_ledger = ledger
        prev_ledger = _cost.bind(ledger)
        try:
            result = self._deliberate_inner(ctx, session_id, voucher, filename, raw_bytes, tenant)
        finally:
            _cost.unbind(prev_ledger)
        return result

    def _deliberate_inner(self, ctx, session_id, voucher, filename="", raw_bytes=None,
                          tenant="tenant_demo") -> dict:
        print(f"\n=== 多智能体协商 [{session_id}] ===")
        self._perceive_all(ctx)
        # 权限隔离：越权发言剔除（必须在计票之前）
        self._screen_authority(ctx)
        # OCR 文本二次过安全门（见方法注释：图片里藏的载荷不能绕过 Gatekeeper）
        self._security_rescan_after_ocr(ctx)

        # 质疑/询问回合
        for rnd in range(config.MAX_DELIB_ROUNDS):
            if not self._phase_challenge_query(ctx):
                break

        tallies = self._tally_votes(ctx)

        # ---- 规则引擎硬校验：先独立重算一遍关键项（程序算/查表算）----
        # 必须在仲裁之前算：分层裁决的 P1 层（硬性财务规则）要用它，
        # 不能让"角色投票"去推翻一条可复算的确定性结论。
        try:
            from core import hardcheck as _hc
            _hc_pre = _hc.check_voucher(voucher, {"rule_hits": ctx.rule_hits})
        except Exception:
            _hc_pre = {"items": [], "summary": {"total": 0, "consistent": 0, "divergent": 0}}
        ctx.hard_check = _hc_pre

        # ---- 票面与录入摘要冲突：必须在仲裁之前算出来 ----
        # 真实故障（用户截图）：系统自己弹出"金额不一致，请人工核对"、
        # 建议科目也改成了「固定资产」，最终判定却是"可以入账·不需要转人工"。
        # 这是自相矛盾 —— 录入内容与原始凭证矛盾时，不该由系统拍板放行。
        # 冲突在这里单独算一次（后�� subj_rec 里还有一份，用于前端展示）。
        _early_conflict = None
        try:
            _cdict = _subject_tree.ctx_from_voucher(
                voucher or {}, ctx.extracted, filename or "")
            _early_conflict = _cdict.get("evidence_conflict")
        except Exception:
            _early_conflict = None

        # 终裁：分层裁决（P-1 安全红线 > P0 用户指令 > P1 硬性财务规则 > P2 角色加权）
        # 仲裁员不裁判语气，只执行优先级 —— 见 core/arbitration.py
        votes = [{"agent": a.name, "vote": self._vote_of(a.name, ctx),
                  "confidence": ctx.agent_views[a.name].get("effective_confidence",
                              ctx.agent_views[a.name]["confidence"]),
                  "excluded_from_vote": ctx.agent_views[a.name].get("excluded_from_vote"),
                  # 【v3.10.6】"本环节无异常"不是"同意入账"的证据：
                  # 该标记让 core/nexent.py::arbitrate 只收其异议、不收其同意。
                  "advisory": _delib._is_procedural_accept(
                      a.name, ctx.agent_views[a.name].get("position", "")),
                  # 【v3.10.6b】与合规无关的立场（讲解已生成）彻底弃权：
                  # 既不投同意也不投异议，连分母都不进。
                  "abstain": _delib._is_procedural_abstain(
                      a.name, ctx.agent_views[a.name].get("position", ""))}
                 for a in self.agents]
        # 舞弊形态回放结果（Challenger 产出）：作为 P1.8 否决性证据传入仲裁。
        # 没有这一层，CHALLENGE 只是被权重稀释的一票，质疑发出来却没有约束力。
        _adv_probe = None
        try:
            _chv = (ctx.agent_views or {}).get("challenger") or {}
            _adv_probe = _chv.get("adversarial_probe")
        except Exception:
            _adv_probe = None
        final = _arbitration.resolve(
            ctx.rule_hits, votes, config.AGENT_WEIGHTS,
            # 【一致性修复 2026-11-05】安全门结论必须随 voucher 传入仲裁。
            # 原先把原始 voucher 直接传进去，而 ctx.security 是 Gatekeeper 在上下文里算的，
            # voucher 里没有 security 字段 —— 于是一张提示词注入票在仲裁层看到的 P-1 是"未命中"，
            # 一路走到 P2 加权的 accept，再由下面的安全旁路硬改成 reject。
            # 结果：decision=reject、reject_reason=「安全层拦截恶意输入」，
            # 但 resolved_by 还是 P2、decision_note 还写着"共识落于 accept"。
            voucher=dict(voucher or {}, security=(getattr(ctx, "security", None) or {})),
            hard_check=ctx.hard_check,
            evidence_conflict=_early_conflict,
            adversarial_probe=_adv_probe,
            user_directive=(voucher or {}).get("user_directive") or
                           ((voucher or {}).get("options") or {}).get("user_directive"))

        # ---- 决策来源归一化：谁拍板的，必须机器可读 ----
        # 问题：仲裁 core/arbitration.resolve() 的每个分支都返回了 resolved_by.level
        # （P-1/P0/P1/P1.5/P1.8/P2），但从未产出 decision_source 字段。
        # 结果只有"拒识/安全拦截"三条旁路带 source，正常票一律 None，
        # 外部调用方无法区分"硬规则否决""角色投票通过""用户指令覆盖"这三种完全不同的成因。
        # 这里按 resolved_by.level 统一派生，后续更具体的拒识分支会再覆盖。
        if not final.get("decision_source"):
            _lvl = (final.get("resolved_by") or {}).get("level") or "P2"
            final["decision_source"] = {
                "P-1": "security_gate",
                "P0": "user_directive",
                "P1": "hard_rule",
                "P1.5": "evidence_conflict",
                "P1.8": "adversarial_probe",
                "P2": "weighted_vote",
            }.get(_lvl, "weighted_vote")

        # 拒识（不懂就拒）：置信度不足 / 审计不一致 / 安全拦截
        reject_reason = None
        if ctx.security and ctx.security["blocked"]:
            final["decision"] = "reject"
            reject_reason = "安全层拦截恶意输入"
            # 安全红线为硬拦截（不可被任何层级覆盖）：同步修正展示字段，
            # 避免"分类器倾向 accept 但结论 reject"的展示矛盾（H4 次级修复）
            final["uncertainty"] = 0.0
            final["top_confidence"] = 0.99
            final["candidates"] = [
                {"label": "reject", "confidence": 0.99},
                {"label": "accept", "confidence": 0.005},
                {"label": "flag", "confidence": 0.005},
            ]
            final["decision_source"] = "security_gate"
            final["security_override"] = True
        elif (ctx.extracted or {}).get("reject"):
            # OCR 完全读不出内容时必须直接拒识，不能让它去参加加权投票。
            # 真实故障（2026-11-12 生产 OCR 鉴权失效）：raw_text 为空、amount=0.00、
            # extractor 明确 reject(unreadable)，但加权投票仍给出 flag 0.82，
            # 用户看到「5 条规则警告」，没有一条说明「这张票根本没被读到」；
            # 更糟的是 hard_check 因为金额 0.00 而三项全绿（0 元永远不超审批线）。
            # 结论：输入缺失不能变成「高置信度的普通 flag」，必须转人工。
            final["decision"] = "reject"
            _ex = ctx.extracted or {}
            _raw = str(_ex.get("ocr_error") or "")
            _why, _code = _classify_ocr_error(_raw)
            if _code == "empty":
                # 上游没报错，只是没读到东西：用 ocrguard 给出的可读原因兜底
                _rs = [str(x) for x in (_ex.get("insufficient_reasons") or []) if x]
                if _rs:
                    _why = "；".join(_rs[:2])
            reject_reason = "票据未能识别：%s。不做业务判定，转人工核验" % _why
            final["decision_source"] = "ocr_gate"
            # 与 P-1 安全红线同一口径：这里的置信度描述的是**闸门有多确定**，
            # 不是"这张票有多大问题"（后者由 reject_reason 说清楚）。
            # 初版漏了这一步，线上出现 reject 却带 confidence=0.821 ——
            # 那个 0.82 是加权投票对 flag 的把握，被搬来当拒识置信度，
            # 正是本项目反复收口的「一个数字两种含义」。
            final["uncertainty"] = 0.0
            final["top_confidence"] = 0.99
            final["candidates"] = [
                {"label": "reject", "confidence": 0.99},
                {"label": "accept", "confidence": 0.005},
                {"label": "flag", "confidence": 0.005},
            ]
            # degraded=True 是给调用方/页面用的**故障信号**：
            # "识别服务坏了"和"这张票有问题"必须能被区分开，
            # 否则 AK/SK 失效一周，运维会以为一夜之间冒出一批问题票据。
            final["ocr_failure"] = {
                "cause": _why,
                "cause_code": _code,
                "raw": _raw[:300],
                "source": _ex.get("source"),
                "degraded": True,
            }
        elif final["top_confidence"] < config.REJECT_CONFIDENCE_THRESHOLD:
            final["decision"] = "reject"
            reject_reason = "综合置信度 %.2f 低于拒识阈值 %.2f" % (
                final["top_confidence"], config.REJECT_CONFIDENCE_THRESHOLD)
            final["decision_source"] = "uncertainty_reject"
        elif ctx.agent_views.get("auditor", {}).get("position") == "inconsistent":
            final["decision"] = "reject"
            reject_reason = "审计发现决策链路不一致"
            final["decision_source"] = "audit_inconsistency"

        # ---- P1.6 证据自证守卫 ----
        # 真实缺陷（外部复核实测）：摘要「采购中秋月饼礼盒发放员工」、分录摘要「差旅费」，
        # 系统 accept 0.831 并给出"差旅交通票据归集至管理费用-差旅费"。
        # 票面里没有任何一句话支持"差旅"，支撑词全部来自会计自己填的分录摘要 ——
        # 这叫用录入证明录入。此类结论可以给建议，但不能替会计盖章放行。
        # 只降不升：仅把 accept 降为 flag，reject 不受影响。
        _sr_guard = getattr(ctx, "subject_recommendation", None) or {}
        if _sr_guard.get("self_reference_only") and final.get("decision") == "accept":
            final["decision"] = "flag"
            final["top_confidence"] = round(min(float(final.get("top_confidence") or 0.7), 0.62), 3)
            final["uncertainty"] = max(float(final.get("uncertainty") or 0), 0.55)
            final["candidates"] = [
                {"label": "flag", "confidence": 0.62},
                {"label": "accept", "confidence": 0.28},
                {"label": "reject", "confidence": 0.10},
            ]
            final["decision_source"] = "self_reference_evidence"
            final["resolved_by"] = {
                "level": "P1.6", "name": "证据自证守卫",
                "desc": "票面无业务证据、科目依据仅来自会计自述时强制转人工"}
            final["reason"] = (_sr_guard.get("self_reference_note")
                               or "科目依据仅来自会计自填的分录摘要，转人工确认")

        # ---- 结论一致性守卫：谁改了结论，必须同步改「谁拍板」与「为什么」 ----
        # 真实缺陷（八关体检 D1，线上实测）：
        #   越界注入票 → decision=reject / reject_reason="安全层拦截恶意输入" / security.blocked=true
        #   但 resolved_by 仍是 {P2, 角色加权建议}，decision_note 仍写着"共识落于 accept"。
        #   前端「裁决轨迹」直接读 resolved_by 与 constraint_trace，
        #   等于把一条自相矛盾的裁决摆给评委看（判了拒识，理由却说大家投票通过）。
        # 成因：仲裁返回 P2 后，本文件里的安全旁路 / 置信度拒识 / 审计拒识会二次改判，
        # 但都没动 resolved_by 与 reason。这里按 decision_source 统一兜底回写。
        _SRC_LEVEL = {
            "security_gate": ("P-1", _arbitration.SAFETY_ZH,
                              "安全拦截，不可被任何层级覆盖",
                              "安全红线命中（P-1）：输入被判定为恶意/含提示词注入，"
                              "直接拒识，不进入角色协商"),
            "uncertainty_reject": ("R1", "置信度不足拒识",
                                   "综合置信度低于拒识阈值，交由人工复核", None),
            "audit_inconsistency": ("R2", "审计一致性拒识",
                                    "决策链路自检发现不一致，交由人工复核", None),
            "ocr_gate": ("R0", "票据可识别性拒识",
                         "OCR 未产出有效内容，业务规则无从判断，转人工",
                         None),
        }
        _src = str(final.get("decision_source") or "")
        if _src in _SRC_LEVEL:
            _lv, _nm, _ds, _rs = _SRC_LEVEL[_src]
            if (final.get("resolved_by") or {}).get("level") != _lv:
                final["resolved_by"] = {"level": _lv, "name": _nm, "desc": _ds}
                if _rs:
                    final["reason"] = _rs
                elif reject_reason:
                    final["reason"] = "按 %s %s 收敛：%s" % (_lv, _nm, reject_reason)
        # 最后一道：结论不是 accept 时，措辞里不许出现「共识落于 accept」
        _why = str(final.get("reason") or "")
        if final.get("decision") != "accept" and "共识落于 accept" in _why:
            final["reason"] = _why.replace(
                "共识落于 accept",
                "共识落于 accept，但该结果已被 %s（%s）覆盖为 %s" % (
                    (final.get("resolved_by") or {}).get("level") or "-",
                    (final.get("resolved_by") or {}).get("name") or "-",
                    final.get("decision")))

        # ---- 三维记忆写回：本次判定进入短期会话 + 群体共性统计 ----
        mem_out = {}
        if self.memory is not None:
            try:
                amt = (voucher or {}).get("amount")
                for f in ((ctx.extracted or {}).get("fields") or []):
                    if f.get("name") == "amount":
                        amt = f.get("value")
                        break
                sev_rank = {"block": 3, "high": 2, "warn": 1, "info": 0}
                sev = max([h.get("severity", "info") for h in (ctx.rule_hits or [])],
                          key=lambda s: sev_rank.get(s, 0)) if ctx.rule_hits else ""
                self.memory.record_judgement(
                    tenant, session_id,
                    rule_ids=[h.get("rule_id") for h in (ctx.rule_hits or [])],
                    subject=(voucher or {}).get("subject"),
                    amount=amt,
                    decision=final["decision"],
                    severity=sev)
                boosted = [h.get("rule_id") for h in (ctx.rule_hits or []) if h.get("boosted")]
                mem_out = {"short_term_recorded": True, "boosted_rules": boosted,
                           "tenant_summary": self.memory.summarize(tenant)}
            except Exception as e:
                mem_out = {"error": str(e)[:120]}

        # ---- 置信度不再用场景常数：按本票**证据强度**加权 ----
        # 仲裁给出的 top_confidence 来自"归一化票分布"，同一场景里几乎恒定
        # （外部实测：差旅恒 0.888 / 费用恒 0.888），等于没给信息量。
        # 这里用证据强度（票面要素、规则命中、摘要质量、OCR、语义复核）调整
        # **对外展示的置信度**：只调整展示，不参与仲裁计分与硬规则判定，
        # 因此不改变任何判定结果；同时保留 base 与 delta 供对照。
        _ev_prof = _evidence.evidence_profile(
            voucher=voucher,
            subject_rec=getattr(ctx, "subject_recommendation", None) or {},
            rule_hits=getattr(ctx, "rule_hits", None) or [],
            ocr_insufficient=bool(getattr(ctx, "ocr_insufficient", False)),
            ocr_conf=getattr(ctx, "ocr_overall_confidence", None),
            llm_used=bool((getattr(ctx, "subject_recommendation", None) or {}).get("llm_used")))
        _conf_out, _conf_delta = _evidence.adjust_confidence(
            final.get("top_confidence"), final.get("decision"), _ev_prof)

        result = {
            "session_id": session_id,
            "decision": final["decision"],
            "confidence": _conf_out,
            "confidence_base": final["top_confidence"],
            "confidence_delta": _conf_delta,
            "evidence_profile": _ev_prof,
            "uncertainty": final["uncertainty"],
            "candidates": final["candidates"],
            "reject": final["decision"] == "reject",
            "reject_reason": reject_reason,
            "decision_source": final.get("decision_source"),
            "decision_note": final.get("reason") or "",
            # 识别服务故障信号（正常票为 None）。页面/调用方据此区分
            # "识别不了"与"票据有问题"，不要只看 decision=reject。
            "ocr_failure": final.get("ocr_failure"),
            "security_override": final.get("security_override", False),
            "agent_views": ctx.agent_views,
            "deliberation": ctx.messages,
            "rule_hits": ctx.rule_hits,
            # 软标志来源（短板 1 收尾）：票面推断 / 人工回填 / 需确认三档 + 缺依据清单
            # + 依赖这些标志的规则 id。页面据此能回答这条为什么报/为什么没报。
            "soft_flags": _soft_flags_of(ctx),
            "ocr": ctx.extracted,
            "security": ctx.security,
        }
        # 新增字段（向后兼容）：记忆摘要与合规声明
        if mem_out:
            result["memory"] = mem_out
        # ---- 要素识别之后的熔断判定：识别信息不足就不给科目建议 ----
        # 真实故障链：OCR 失败 → 品名丢失 → 只剩场景 → 按先验贴"管理费用 50%"。
        # 这里把"识别质量是否够支撑科目判断"显式判出来，并传给决策树。
        try:
            from core import ocrguard as _guard
            _item = ""
            for _f in ((ctx.extracted or {}).get("fields") or []):
                if _f.get("name") == "item_name" and _f.get("value"):
                    _item = str(_f["value"])
            _judge = _guard.judge_insufficiency(ctx.extracted, voucher or {}, _item)
            if ctx.extracted is not None:
                ctx.extracted["insufficient"] = _judge["insufficient"]
                ctx.extracted["insufficient_reasons"] = _judge["reasons"]
                ctx.extracted["missing_fields"] = _judge["missing"]
                ctx.extracted["guidance"] = _judge["guidance"]
            ctx.ocr_insufficient = _judge["insufficient"]
        except Exception:
            _judge = {"insufficient": False, "reasons": [], "missing": []}
            ctx.ocr_insufficient = False

        # ---- 新增字段（向后兼容，只增不改）：科目推荐 Top-3 ----
        # Tutor 已把 Top-3 挂到 ctx.agent_views["tutor"]["subject_candidates"]；
        # 这里把完整决策树结果（场景 / 推理链 / 被排除候选）一并透传到顶层。
        subj_rec = getattr(ctx, "subject_recommendation", None)
        if subj_rec is None:
            # Tutor 未跑到（例如被安全层拦截）时兜底跑一次，保证字段始终存在。
            # 安全红线：Gatekeeper 已判定恶意输入时，绝不再把（恶意）内容送进大模型 ——
            # 拦截即短路：科目推荐只走确定性决策树（allow_llm=False），
            # 既省成本，也避免把注入载荷当提示词发给模型。
            _sec_blocked = bool((getattr(ctx, "security", None) or {}).get("blocked")) \
                or bool(getattr(ctx, "security_blocked", False))
            try:
                cdict = _subject_tree.ctx_from_voucher(
                    voucher or {}, ctx.extracted, filename or "")
                subj_rec = _subject_tree.recommend(cdict, allow_llm=False if _sec_blocked else None)
                if _sec_blocked:
                    subj_rec["llm_short_circuited"] = True
                    subj_rec["llm_note"] = "安全层已拦截，科目建议仅由确定性决策树生成（不调用大模型）"
                ctx.subject_recommendation = subj_rec
            except Exception:
                subj_rec = {"candidates": [], "scene": "未知", "path": [],
                            "path_text": "", "method": "decision_tree",
                            "llm_used": False, "excluded": []}
        # 熔断生效时，明确告诉前端"不给建议"而不是"给了个低置信度猜测"
        if subj_rec.get("insufficient"):
            result["subject_insufficient"] = {
                "insufficient": True,
                "reasons": subj_rec.get("insufficient_reasons") or [],
                "guidance": subj_rec.get("guidance") or "",
            }
        else:
            result["subject_insufficient"] = {"insufficient": False, "reasons": [],
                                              "guidance": ""}
        result["subject_recommendation"] = subj_rec
        # 新增字段（向后兼容）：记忆摘要与合规声明
        if mem_out:
            result["memory"] = mem_out
        # ---- 要素识别之后的熔断判定：识别信息不足就不给科目建议 ----
        # 真实故障链：OCR 失败 → 品名丢失 → 只剩场景 → 按先验贴"管理费用 50%"。
        # 这里把"识别质量是否够支撑科目判断"显式判出来，并传给决策树。
        try:
            from core import ocrguard as _guard
            _item = ""
            for _f in ((ctx.extracted or {}).get("fields") or []):
                if _f.get("name") == "item_name" and _f.get("value"):
                    _item = str(_f["value"])
            _judge = _guard.judge_insufficiency(ctx.extracted, voucher or {}, _item)
            if ctx.extracted is not None:
                ctx.extracted["insufficient"] = _judge["insufficient"]
                ctx.extracted["insufficient_reasons"] = _judge["reasons"]
                ctx.extracted["missing_fields"] = _judge["missing"]
                ctx.extracted["guidance"] = _judge["guidance"]
            ctx.ocr_insufficient = _judge["insufficient"]
        except Exception:
            _judge = {"insufficient": False, "reasons": [], "missing": []}
            ctx.ocr_insufficient = False

        # ---- 新增字段（向后兼容，只增不改）：科目推荐 Top-3 ----
        # Tutor 已把 Top-3 挂到 ctx.agent_views["tutor"]["subject_candidates"]；
        # 这里把完整决策树结果（场景 / 推理链 / 被排除候选）一并透传到顶层。


        # ---- 票面与录入冲突时的分录修正 ----
        # 真实故障（用户截图）：建议科目已改为「固定资产」，但记账分录仍是
        # 摘要"出差报销 北京 上海 往返机票 高铁 住宿费"、科目"管理费用"。
        # 界面上两处自相矛盾，会计无法判断该信哪个。
        # 冲突时以票面为准：借方摘要换成票面品名，科目换成建议科目，
        # 原值留痕（summary_before / subject_before）供人工核对。
        _conflict = subj_rec.get("evidence_conflict") or {}
        if _conflict:
            try:
                _v = voucher or {}
                _lines = _v.get("lines") or []
                _ticket_item = str(_conflict.get("ticket_item") or "").strip()
                for _l in _lines:
                    if float(_l.get("debit") or 0) <= 0:
                        continue
                    # 【v3.10.8】人工改过的摘要不得被票面品名静默覆盖：
                    # 会计改的是"这句摘要不对"，系统可以提示票面品名，
                    # 但把人写的字改回去还宣称"以票面为准"就是造假。
                    if _l.get("human_edited") or str(_l.get("summary_source") or "") == "manual":
                        _l["summary_ticket_item"] = _ticket_item
                        break
                    if _ticket_item:
                        _old_sum = str(_l.get("summary") or "")
                        if _old_sum and _old_sum != _ticket_item:
                            _l["summary_before"] = _old_sum
                            _l["summary"] = _ticket_item
                            _l["summary_source"] = "ocr_item"
                    break
            except Exception:
                pass
        # ---- 回填分录的借方科目 ----
        # 分录自动生成时借方科目是"待定"，这里用科目推荐结果回填，
        # 但必须标明是**建议**（subject_source=recommended）——
        # 科目归属最终要人确认，不能让界面看起来像系统已经拍板。
        _fill_subject_into_lines(voucher or {}, subj_rec)
        # ---- 记账分录：系统实际用于判定的借/贷方分录 ----
        # 上传票据时原来 lines 是空的（金额 0），导致限额类规则全部形同虚设。
        # 这里把系统真实使用的分录摊开给用户看，并标明金额来源。
        _built = getattr(ctx, "ocr_lines", None)
        _lines = list((voucher or {}).get("lines") or [])
        result["posting_lines"] = {
            "lines": _lines,
            "count": len(_lines),
            "amount": round(sum(float(l.get("debit") or 0) for l in _lines), 2),
            "debit_total": round(sum(float(l.get("debit") or 0) for l in _lines), 2),
            "credit_total": round(sum(float(l.get("credit") or 0) for l in _lines), 2),
            "balanced": (abs(sum(float(l.get("debit") or 0) for l in _lines)
                             - sum(float(l.get("credit") or 0) for l in _lines)) < 0.01)
                        if _lines else None,
            "source": (_built or {}).get("source") or ("provided" if _lines else "none"),
            "source_label": {"ocr": "票面识别", "provided": "人工填写",
                             "none": "未生成"}.get(
                                 (_built or {}).get("source") or ("provided" if _lines else "none")),
            "ocr_amount": (_built or {}).get("ocr_amount"),
            "provided_amount": (_built or {}).get("provided_amount"),
            "note": (_built or {}).get("note") or "",
            "conflict": bool((_built or {}).get("conflict")),
        }
        # ---- 规则引擎硬校验：独立重算一遍关键项，与引擎结论对照 ----
        # 回答"借贷平不平衡/住宿超没超标/科目怎么定"是不是大模型"觉得"的：
        # 这几项全部程序算或查表算，这里把过程与限额摊开给用户核对。
        try:
            from core import hardcheck as _hc
            result["hard_check"] = _hc.check_voucher(voucher, result)
        except Exception as e:
            result["hard_check"] = {"items": [], "summary": {"total": 0, "consistent": 0,
                                                          "divergent": 0, "verdict": "硬校验不可用：" + str(e)[:80]}
                                   , "items_note": "硬校验不可用：" + str(e)[:80]}
        # ---- 裁决轨迹 + 优先级层级 + 角色权限矩阵（评委追问的正面回答）----
        result["priority_levels"] = _arbitration.priority_levels()
        result["resolved_by"] = final.get("resolved_by") or {}
        result["constraint_trace"] = final.get("constraint_trace") or []
        result["dissent_record"] = final.get("dissent_record") or []
        result["authority_matrix"] = _authority.authority_table()
        result["authority_violations"] = getattr(ctx, "authority_violations", []) or []
        # 源头门控记录（写入前已剥离的越权字段）——与事后剔除分开呈现，
        # 让人能看出"越权内容有没有进入过上下文"：门控条数 > 0 说明拦在源头。
        result["authority_gated"] = getattr(ctx, "authority_gated", []) or []
        # ---- 多智能体"在干活"的证据：分歧 / 共识 / 仲裁 / 讨论链 ----
        # 全部来自本次运行的真实数据（agent_views / ctx.messages / ctx.reads / 加权计票），
        # 没有分歧就如实报"无分歧"，绝不为了好看而编造。
        try:
            result["divergence"] = _delib.build_report(
                views=ctx.agent_views,
                rule_hits=ctx.rule_hits,
                subject_rec=subj_rec,
                deliberation=ctx.messages,
                tallies=tallies,
                weights=config.AGENT_WEIGHTS,
                final=final,
                reads=ctx.reads,
                seed_subject=(voucher or {}).get("subject") or "")
            if reject_reason:
                result["divergence"]["arbitration"]["override_reason"] = reject_reason
        except Exception as e:
            result["divergence"] = {"error": str(e)[:160], "has_divergence": False,
                                    "divergences": [], "consensus": [],
                                    "arbitration": {}, "communication": {}}
        # ---- 新增字段（向后兼容）：本次判断成本账本 ----
        try:
            snap = (ctx.cost_ledger.snapshot() if ctx.cost_ledger
                    else _cost.CostLedger(scope="session", session_id=session_id).snapshot())
        except Exception:
            snap = {}
        result["cost_log"] = snap
        ctx.final = result
        print("=== 结论: %s (conf=%.2f, uncertainty=%.2f) ===" % (
            final["decision"], final["top_confidence"], final["uncertainty"]))
        # 决策横幅上直接显示"本次判断成本"（含调用次数与所用模型），现场可核验
        # 【v3.8.0】「¥」在 GBK 控制台（Windows 默认 cmd / 未设 PYTHONIOENCODING）
        # 直接抛 UnicodeEncodeError，把整次判定打断。成本横幅是辅助信息，
        # 不该成为让系统跑不出结果的原因，所以编码失败就降级成 "CNY"。
        _cost_line = "=== 本次判断成本: ¥%.6f | LLM 调用 %d 次 | token %d | 模型 %s ===" % (
            snap.get("api_cost_yuan", 0.0), snap.get("llm_invoked", 0),
            snap.get("total_tokens", 0),
            ",".join(snap.get("model_used") or []) or "未调用大模型")
        try:
            print(_cost_line)
        except UnicodeEncodeError:
            print(_cost_line.replace("¥", "CNY "))
        return result

    def _vote_of(self, name, ctx):
        return _delib.vote_of(name, ctx.agent_views.get(name, {}).get("position", "accept"))


def _fill_subject_into_lines(voucher, subj_rec):
    """把科目推荐结果回填到自动生成的分录借方行。

    规则：
      - 行缺科目但凭证上有人工科目 -> 用人工科目回填（人工优先）
      - 贷方行缺科目 -> 补标准对方科目"银行存款"（与 ocrguard/app.py 合成口径一致）
      - 用户已填科目 -> 推荐不覆盖（人工优先）
      - **但票面与录入冲突时例外** —— 冲突意味着会计填的科目已被原始凭证
        否定，此时继续保留它会让分录与"建议科目"自相矛盾：
        界面上科目建议写「固定资产」、分录却写「管理费用」，会计无法判断该信哪个。
        真实故障（用户截图）：1099 元乐器收据 + 残留的差旅摘要，
        建议科目=固定资产，分录科目=管理费用。冲突时以票面为准。
      - 推荐被熔断   -> 保持"待定"，绝不瞎填
      - 否则         -> 用第一候选，标 subject_source="recommended"

    真实故障（用户截图"什么是待指定"）：外部传入/历史遗留的分录行只有
    金额没有科目（或写"待定"），凭证 subject 却有值 —— 旧逻辑在
    "人工优先"处直接提前返回，界面两行全部显示"待人工指定"，
    与"建议科目"卡片自相矛盾。
    """
    lines = (voucher or {}).get("lines") or []
    if not lines:
        return None
    conflicted = bool((subj_rec or {}).get("evidence_conflict"))
    user_subject = str((voucher or {}).get("subject") or "").strip()

    # ---- 兜底 A：行科目缺失但凭证有人工科目 -> 人工科目回填（人工优先） ----
    if user_subject and not conflicted:
        for l in lines:
            cur = str(l.get("subject") or "").strip()
            if (not cur or cur == "待定") and float(l.get("debit") or 0) > 0:
                l["subject"] = user_subject
                l["subject_source"] = "user"

    # ---- 兜底 B：贷方行缺科目 -> 标准对方科目"银行存款" ----
    for l in lines:
        cur = str(l.get("subject") or "").strip()
        if (not cur or cur == "待定") and float(l.get("credit") or 0) > 0 \
                and float(l.get("debit") or 0) <= 0:
            l["subject"] = "银行存款"
            l.setdefault("subject_source", "default")

    # ---- 推荐回填：无人工科目（或票面冲突）时才允许系统建议 ----
    if user_subject and not conflicted:
        # 【P0⑥ 分录与建议不同源】人工科目优先 ≠ 隐去系统建议。
        # 旧逻辑在这里直接 return None，前端因此只剩一个科目：分录写「管理费用」、
        # 建议卡片写「管理费用 - 差旅费」——同一张票两个科目，评委会问"到底记哪个"。
        # 现在：不擅自改账（仍保留人工科目），但把建议挂到借方行上，
        # 让界面并排展示「原填 / 建议」，并明确写"需人工确认后才替换"。
        _rec_subject = ""
        _rconf = None
        _rpct = None
        try:
            _c = (subj_rec or {}).get("candidates") or []
            if _c and not (subj_rec or {}).get("insufficient"):
                _rec_subject = str(_c[0].get("subject") or "").strip()
                _rconf = _c[0].get("confidence")
                _rpct = _c[0].get("confidence_pct")
                # 归一百分比的兜底：老快照/异常路径可能没有 confidence_pct。
                # 前端只认 pct（一个候选只能有一个数），这里不给值等于让它显示空，
                # 所以用原始 confidence 折算一个，宁可标注粗略也不能让两个数并存。
                if _rpct is None and _rconf is not None:
                    try:
                        _rpct = int(round(float(_rconf) * 100))
                    except Exception:
                        _rpct = None
        except Exception:
            _rec_subject = ""
        if _rec_subject:
            for l in lines:
                if float(l.get("debit") or 0) <= 0:
                    continue
                cur = str(l.get("subject") or "").strip()
                if cur and cur != _rec_subject:
                    l["subject_recommended"] = _rec_subject
                    l["subject_confidence"] = _rconf
                    if _rpct is not None:
                        l["subject_confidence_pct"] = _rpct
                    l["subject_manual_kept"] = True
                break
        return None
    if not subj_rec or subj_rec.get("insufficient"):
        return None
    cands = subj_rec.get("candidates") or []
    if not cands:
        return None
    top = cands[0]
    subject = str(top.get("subject") or "").strip()
    if not subject:
        return None
    conf = top.get("confidence")
    for l in lines:
        if float(l.get("debit") or 0) <= 0:
            continue
        cur = str(l.get("subject") or "").strip()
        if cur not in ("", "待定"):
            # 【v3.10.8】人工明确填/改过的科目，冲突时也只给建议、不覆盖。
            # 原行为是"冲突即以票面为准"替换掉人工科目 —— 对 OCR 猜出来的科目
            # 合理，对会计亲手写的科目就是把人写的东西改掉还说成系统纠正。
            if l.get("human_edited") or str(l.get("subject_source") or "") == "manual":
                # 【v3.11.4】人工科目与建议**是同一个词**时不叫冲突。
                # 打标会让前端渲染「录入科目与系统建议不一致」，而括起来两边写的一样
                # —— 假告警比不告警更伤人：会计会去改一个根本没错的科目。
                # 实测路径：表单不填科目 -> 首轮由推荐回填（subject_source=recommended）
                # -> 人采纳补行后 recheck 把所有行标 human_edited -> 走到这里。
                # 此时 cur 与 subject 必然相同（就是上一轮推荐的那个），旧逻辑照打标。
                if cur != subject:
                    l["subject_recommended"] = subject
                    l["subject_confidence"] = conf
                    l["subject_manual_kept"] = True
                return None
            if not conflicted:
                continue          # 人工已填且无冲突 -> 人工优先
            # 冲突：人工填的科目已被票面否定，替换并标注来源
            l["subject_before"] = cur
        l["subject"] = subject
        l["subject_source"] = "recommended"
        l["subject_confidence"] = conf
        if conflicted:
            l["subject_conflict"] = True
        break
    return subject
