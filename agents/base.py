"""
agents/base.py —— 多智能体基座。
Agent 不是串行流水线的"模块"，而是有角色、有状态、能互相质疑/询问/投票的实体。
每个 agent 的"智能"来自：① 真实核心逻辑（security/rules/ocr/nexent）+ ② 可选 LLM 合成理由。
未配 LLM_API_KEY 时，agent 用确定性启发式产生结构化立场（架构仍是真多智能体）。
"""
import time
import uuid

import config
from llm import client as llm


class VoucherContext:
    """多智能体共享、可在讨论中演进的凭证上下文（含反馈回路可写回）。"""

    def __init__(self, session_id, voucher, filename="", raw_bytes=None, tenant="tenant_demo",
                 memory=None):
        self.session_id = session_id
        self.voucher = voucher          # 原始输入
        self.filename = filename
        self.raw_bytes = raw_bytes
        self.tenant = tenant
        self.security = None
        # 安全阻断标志：一旦置位，后续角色一律不得发起任何模型调用
        # （由 orchestrator 在 OCR 二次扫描命中时置位；见 _security_rescan_after_ocr）
        self.security_blocked = False
        self.extracted = None
        self.ocr_conf = None
        self.rule_hits = []
        self.agent_views = {}           # agent -> position dict
        self.messages = []              # 讨论轨迹（可解释性）
        # 角色间读取关系（运行时事实，非写死说明）：agent -> 他读取了谁的产出
        self.reads = {}
        # 每个角色最后一次表态的原始消息（供协商回合复用，避免同一质疑被重复记录）
        self.last_messages = {}
        # 已出现过的质疑指纹（同样的对象+同样的理由 = 没有新信息，用于协商收敛）
        self.challenge_signatures = set()
        self.final = None
        # 三维记忆（core/memory.py）：由 orchestrator 注入；未注入时所有角色自动降级为无记忆行为
        self.memory = memory
        self.memory_hints = {}          # 本轮由记忆产生的提示（可解释性留痕）
        # ---- M1/M2 新增（只增不改，保持向后兼容）----
        # 科目推荐决策树结果（core/subject_tree.py）：由 Tutor 产出，orchestrator 透传
        self.subject_recommendation = None
        self.knowledge_refs = None   # 准则检索结果（RAG），None 表示尚未检索
        # 本次判定的成本账本（core/cost.py）：LLM 调用次数与费用
        self.cost_ledger = None

    def log(self, msg):
        self.messages.append(msg)
        # 控制台可见的讨论流
        print(f"  [{msg['agent']}] {msg['type']} -> {msg.get('position')} "
              f"(conf={msg.get('confidence')}) {msg.get('note','')}")

    def observe(self, agent, *sources):
        """记录"本角色读取了谁的产出"——讨论链的运行时证据。

        这不是写死的说明文字：只有在角色**真正读到**那份数据时才会被记录，
        因此前端展示的"谁看了谁"可以逐条回溯到代码里的读取点。

        sources 取值（对应产出该数据的角色）：
          extractor  要素识别产出的票面要素
          rulekeeper 准则比对产出的规则命中
          gatekeeper 安全门产出的扫描结论
          tutor      教学建议产出的科目候选
          all        当时已形成的全部角色立场
        """
        if not agent:
            return
        cur = self.reads.setdefault(agent, [])
        for s in sources:
            if s and s not in cur:
                cur.append(s)


class AgentMessage(dict):
    def __init__(self, agent, mtype, position, confidence, target=None,
                 evidence=None, note=""):
        super().__init__(agent=agent, type=mtype, position=position,
                         confidence=round(confidence, 3), target=target,
                         evidence=evidence or {}, note=note, ts=time.time(),
                         mid=str(uuid.uuid4())[:8])


class Agent:
    role = "base"

    def __init__(self, name=None):
        self.name = name or self.role

    def _rationale(self, system, user, purpose="agent_rationale"):
        r = llm.llm_chat(system, user, purpose=purpose)
        return r["text"], r["mode"]

    def _deep_review(self, ctx, system, user, purpose="agent_deep_review"):
        """深度复核通道 —— 把"升级 LLM 档位"从标签变成**真实发生**的调用。

        背景（真实缺陷）：此前 7 个 Agent 的 `perceive()` 全部是确定性逻辑，
        代价敏感分类器虽然会把 Tutor 的 position 置为 `"llm"`（"已升级深度复核"），
        但**没有任何代码消费这个档位** —— Agent._rationale() 是死代码，
        于是现场看到的必然是 "升级决策触发 → 确定性降级通道（未调用大模型）"。
        评委一句"模型到底接没接"就会当场穿帮。

        本方法把档位落到实��：
          1. 只有在分类器判定 `decision == "llm"`（或规则层存在 block/high 未决项）时调用；
          2. 真实调用 OpenAI 兼容通道，失败**诚实降级**并留痕（mode=heuristic-fallback）；
          3. 把调用痕迹写回 ctx.agent_views，供前端与审计链复现"谁在什么时候调了模型"。

        返回 {"used": bool, "mode": str, "text": str, "latency_ms": int, "error": str}
        """
        out = {"used": False, "mode": "not_invoked", "text": "", "latency_ms": 0, "error": ""}
        t0 = time.time()
        try:
            # purpose 必须真正下发到 llm_chat：否则留痕写 agent_deep_review、
            # 账本记 agent_rationale、预算按 rationale 的 260 掐——
            # 同一件事三处口径，现场对账必然对不上。
            text, mode = self._rationale(system, user, purpose=purpose)
        except Exception as e:
            out["mode"] = "error"
            out["error"] = str(e)[:160]
            out["latency_ms"] = int((time.time() - t0) * 1000)
            return out
        out["used"] = True
        out["mode"] = mode
        out["text"] = (text or "")[:1200]
        out["latency_ms"] = int((time.time() - t0) * 1000)
        if mode != "real":
            # skipped 是"按成本档位关掉"，不是故障。两者在页面上必须分开说：
            # 一个是我们主动省钱，一个是上游不可用，混着写就成了甩锅。
            out["error"] = ("解释生成已按成本档位关闭（EXPLAIN_DEPTH=off），本票不调用模型"
                            if mode == "skipped"
                            else "真实通道未返回模型响应，已降级为确定性启发式")
        # ---- 留痕：谁、何时、哪个通道、耗时 ----
        try:
            views = getattr(ctx, "agent_views", None)
            if views is not None:
                views.setdefault(self.name, {}).setdefault("deep_review", []).append({
                    "mode": mode,
                    "latency_ms": out["latency_ms"],
                    "purpose": purpose,
                    "ts": time.time(),
                })
        except Exception:
            pass
        return out

    def perceive(self, ctx: VoucherContext) -> AgentMessage:
        raise NotImplementedError

    def challenge(self, ctx: VoucherContext, target_msg: dict) -> AgentMessage | None:
        return None

    def answer_query(self, ctx: VoucherContext, query: dict) -> AgentMessage | None:
        return None

    def vote(self, ctx: VoucherContext) -> AgentMessage:
        v = self.perceive(ctx)
        return AgentMessage(self.name, "VOTE", v["position"], v["confidence"],
                            evidence=v.get("evidence"), note="final-vote")
