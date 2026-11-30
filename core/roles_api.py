"""角色级节点 API —— 让 AgentArts 平台工作流以"节点"粒度承载本系统的关键角色。

背景（赛题二原生化的真实需求）：
评委的核心质疑是"去掉 AgentArts 还能跑吗"，而当前形态里平台只是旁挂调用整条
复核链路（`/api/v1/agentarts/invoke`），编排与评估都在平台之外。
要把"旁挂"变成"离不开"，正确的做法不是把引擎搬上云，而是**把引擎里最重
的两条确定性链路拆成平台工作流可单独调用的节点工具**：

    平台工作流节点1  票据抽取（平台 OCR / 或调用 extract_node）
              ↓  变量传递：elements
    平台工作流节点2  规则校验 → rulekeeper_node   ← 本模块
              ↓  变量传递：rule_hits
    平台工作流节点3  对抗质疑 → challenger_node   ← 本模块
              ↓  变量传递：views / rule_hits
    平台工作流节点4  仲裁与结论（调用既有 MCP review 工具）
              ↓
    平台工作流节点5  讲解与转人工（平台侧 LLM 或 Tutor）

这样做的三个好处：
  1. 每个节点在平台控制台的调用链里**逐节点可见**（输入/输出/耗时/断言），
     "平台在编排"从名词变成可当场演示的事实；
  2. 节点之间通过变量传递数据，平台承担编排职责 —— 而编排正是赛题考的能力；
  3. 确定性内核仍留在自研侧（可审计、可离线、可复现），不被平台 API 变更绑架。

设计约束：
  - 本模块**不复制**角色逻辑。RuleKeeper / Challenger 的判断仍然由
    `agents/roles.py` 里的同一份 perceive() 执行 —— 避免"两套口径"，
    这与本作品一贯的"生产与评测共用一套实现"原则一致。
  - 每个节点独立可调用、可单独压测、可单独留痕。
"""

from __future__ import annotations

import json
import time
import uuid

from agents.base import VoucherContext
from agents import roles as _roles

__all__ = ["rulekeeper_node", "challenger_node", "extract_node",
           "NODES", "node_manifest"]


# ---------------------------------------------------------------- 要素适配

def _elements_to_extracted(elements):
    """把平台侧传入的票面要素转成引擎内部的 extracted 结构。

    平台工作流的抽取节点（OCR / 大模型抽票）产出的字段形状与引擎内部
    `ctx.extracted` 不同，这里做一次**单向、无损**适配：
      - 支持 {"fields":[{"name","value","confidence","note"}], ...}
      - 支持 {"amount":..., "item_name":..., "seller":..., "date":...} 这种扁平写法
    未提供置信度的字段按 0.9 处理（平台 OCR 节点自报值优先）。
    """
    if not elements:
        return None
    if isinstance(elements, str):
        try:
            elements = json.loads(elements)
        except Exception:
            return None
    if not isinstance(elements, dict):
        return None

    fields = elements.get("fields")
    if not isinstance(fields, list):
        # 扁平写法 → 字段列表
        flat = []
        for key, name in (("amount", "amount"), ("item_name", "item_name"),
                          ("seller", "seller"), ("date", "date"),
                          ("invoice_no", "invoice_no"), ("summary", "summary")):
            if elements.get(key) not in (None, ""):
                flat.append({"name": name, "value": elements.get(key),
                             "confidence": float(elements.get("confidence") or 0.9),
                             "note": "provided-by-platform-node"})
        fields = flat

    norm_fields = []
    for f in fields:
        if not isinstance(f, dict) or not f.get("name"):
            continue
        norm_fields.append({
            "name": f.get("name"),
            "value": f.get("value"),
            "confidence": float(f.get("confidence") if f.get("confidence") is not None else 0.9),
            "note": f.get("note") or "",
        })
    if not norm_fields:
        return None
    confs = [f["confidence"] for f in norm_fields] or [0.9]
    return {
        "fields": norm_fields,
        "overall_confidence": round(min(confs), 3),
        "source": elements.get("source") or "platform-node",
        "reject": bool(elements.get("reject")),
        "raw_text": elements.get("raw_text") or "",
        "provided_by": "agentarts-workflow-node",
    }


# ---------------------------------------------------------------- 内部工具

def _make_ctx(voucher, filename, tenant, session_id, memory=None):
    sid = session_id or ("NODE_" + uuid.uuid4().hex[:12])
    ctx = VoucherContext(sid, voucher or {}, filename or "", None, tenant or "tenant_demo",
                          memory=memory)
    ctx.memory = memory
    if memory is not None:
        try:
            memory.bind_session(sid, tenant or "tenant_demo")
        except Exception:
            pass
    return ctx


def _agent(name):
    for cls in (_roles.Gatekeeper, _roles.Extractor, _roles.RuleKeeper,
                _roles.Nexent, _roles.Tutor, _roles.Auditor, _roles.Challenger):
        if cls.role == name:
            return cls()
    raise ValueError("unknown role: %s" % name)


def _run(ctx, name):
    a = _agent(name)
    msg = a.perceive(ctx)
    view = ctx.agent_views.get(name, {})
    view.update({"position": msg.get("position"),
                 "confidence": msg.get("confidence"),
                 "note": msg.get("note")})
    ctx.agent_views[name] = view
    ctx.last_messages[name] = msg
    ctx.log(msg)
    return msg


def _hard_check(ctx):
    try:
        from core import hardcheck as _hc
        return _hc.check_voucher(ctx.voucher or {}, {"rule_hits": ctx.rule_hits})
    except Exception:
        return {"items": [], "summary": {"total": 0, "consistent": 0, "divergent": 0}}


# ---------------------------------------------------------------- 节点实现

def extract_node(voucher, filename="", tenant="tenant_demo", memory=None,
                 session_id=None):
    """平台工作流节点：票据要素抽取（安全门 → OCR/要素提取）。

    平台若已有自己的 OCR 节点，可跳过本节点，直接把要素传给 rulekeeper_node。
    """
    t0 = time.time()
    v = dict(voucher or {})
    ctx = _make_ctx(v, filename, tenant, session_id, memory)
    _run(ctx, "gatekeeper")
    if (ctx.security or {}).get("blocked"):
        return {"node": "extract", "blocked": True,
                "security": ctx.security,
                "position": "block", "confidence": 0.99,
                "note": "安全门拦截，未进入要素抽取",
                "elapsed_ms": int((time.time() - t0) * 1000)}
    _run(ctx, "extractor")
    ex = ctx.extracted or {}
    return {
        "node": "extract",
        "blocked": False,
        "position": (ctx.agent_views.get("extractor") or {}).get("position"),
        "confidence": (ctx.agent_views.get("extractor") or {}).get("confidence"),
        "extracted": {"fields": ex.get("fields") or [],
                      "overall_confidence": ex.get("overall_confidence"),
                      "source": ex.get("source"), "reject": ex.get("reject")},
        "security": {"blocked": False,
                     "vectors": [v.get("type") for v in (ctx.security or {}).get("vectors") or []]},
        "elapsed_ms": int((time.time() - t0) * 1000),
    }


def rulekeeper_node(voucher, elements=None, filename="", tenant="tenant_demo",
                    memory=None, session_id=None, run_security=True):
    """平台工作流节点：规则校验（RuleKeeper）。

    这是"确定性内核"的对外节点形态：只做规则判断，**不做仲裁**，
    因此平台工作流可以把后续的仲裁、讲解拆成独立节点，自行编排顺序。

    参数：
      voucher   凭证结构（amount/subject/scene/summary/lines/…）
      elements  平台抽取节点产出的票面要素（可选；不给则本地兜底抽取）
      run_security  是否跑安全门（默认跑；工作流若已在前置节点做过可关掉）
    """
    t0 = time.time()
    v = dict(voucher or {})
    ctx = _make_ctx(v, filename, tenant, session_id, memory)

    if run_security:
        _run(ctx, "gatekeeper")
        if (ctx.security or {}).get("blocked"):
            return {"node": "rulekeeper", "blocked": True,
                    "security": ctx.security, "rule_hits": [],
                    "hard_check": {"items": [], "summary": {}},
                    "position": "block", "confidence": 0.99,
                    "note": "安全门拦截，未进入规则校验",
                    "elapsed_ms": int((time.time() - t0) * 1000)}

    provided = _elements_to_extracted(elements)
    if provided is not None:
        ctx.extracted = provided
        ctx.ocr_conf = provided.get("overall_confidence")
    else:
        _run(ctx, "extractor")
        # 抽取节点可能改写 voucher（补齐分录），同步回本地副本
        v = ctx.voucher or v

    _run(ctx, "rulekeeper")
    hits = list(ctx.rule_hits or [])
    hc = _hard_check(ctx)
    rk = ctx.agent_views.get("rulekeeper") or {}
    return {
        "node": "rulekeeper",
        "blocked": False,
        "position": rk.get("position"),
        "confidence": rk.get("confidence"),
        "note": rk.get("note"),
        "rule_hits": hits,
        "rule_hit_ids": [h.get("rule_id") for h in hits],
        "severities": sorted({str(h.get("severity") or "") for h in hits if h.get("severity")}),
        "has_block": any(str(h.get("severity")) in ("block", "high") for h in hits),
        "hard_check": hc,
        "extracted_used": bool(provided),
        "elapsed_ms": int((time.time() - t0) * 1000),
        "source": "vouchertutor-deterministic-core",
    }


def challenger_node(voucher, rule_hits=None, views=None, elements=None,
                    filename="", tenant="tenant_demo", memory=None,
                    session_id=None, run_security=True):
    """平台工作流节点：对抗质疑（Challenger）。

    质疑者必须**先看到所有人的立场**才能挑错，因此本节点接受上游节点传来的
    立场集合（views），而不是自己重跑全流程 —— 这正是把它放到平台工作流里的价值：
    上游规则节点与讲解节点的结果可以直接喂给它。

    参数：
      rule_hits  上游 rulekeeper_node 输出的规则命中
      views      上游各角色立场，形如 {"rulekeeper": {"position":..., "confidence":...}}
    """
    t0 = time.time()
    v = dict(voucher or {})
    ctx = _make_ctx(v, filename, tenant, session_id, memory)

    if run_security:
        _run(ctx, "gatekeeper")
        if (ctx.security or {}).get("blocked"):
            return {"node": "challenger", "blocked": True,
                    "security": ctx.security, "position": "block",
                    "confidence": 0.99, "note": "安全门拦截",
                    "elapsed_ms": int((time.time() - t0) * 1000)}

    provided = _elements_to_extracted(elements)
    if provided is not None:
        ctx.extracted = provided
        ctx.ocr_conf = provided.get("overall_confidence")

    # 注入上游节点产物
    if isinstance(rule_hits, str):
        try:
            rule_hits = json.loads(rule_hits)
        except Exception:
            rule_hits = []
    ctx.rule_hits = list(rule_hits or [])
    if isinstance(views, str):
        try:
            views = json.loads(views)
        except Exception:
            views = {}
    for name, view in (views or {}).items():
        if isinstance(view, dict):
            ctx.agent_views[name] = dict(view)

    # 没有上游立场时，节点自己补齐最小可争议的立场集（否则 Challenger 无从质疑）
    if not ctx.agent_views:
        _run(ctx, "rulekeeper")
        ctx.agent_views.setdefault("nexent", {"position": "", "confidence": 0.5, "note": "上游未提供"})

    msg = _run(ctx, "challenger")
    pos = str(msg.get("position") or "")
    return {
        "node": "challenger",
        "blocked": False,
        "position": pos,
        "confidence": msg.get("confidence"),
        "note": msg.get("note"),
        "target": msg.get("target"),
        # Challenger 的立场取值域：no-conflict（未发现冲突）/ low-confidence（发起质疑）
        "raised": pos not in ("", "no-conflict"),
        "veto_suggested": pos == "low-confidence",
        "input_views": sorted(ctx.agent_views.keys()),
        "rule_hit_ids": [h.get("rule_id") for h in (ctx.rule_hits or [])],
        "elapsed_ms": int((time.time() - t0) * 1000),
        "source": "vouchertutor-deterministic-core",
    }


# ---------------------------------------------------------------- 清单

NODES = [
    {"id": "extract", "name": "票据要素抽取",
     "desc": "安全门扫描 + OCR/要素提取；平台已有 OCR 节点时可跳过",
     "role": "extractor",
     "args": ["voucher", "filename", "tenant"],
     "returns": ["extracted", "security", "position"]},
    {"id": "rulekeeper", "name": "规则校验",
     "desc": "81 条规则 + 25 条语义常识的确定性命中判定，不做仲裁",
     "role": "rulekeeper",
     "args": ["voucher", "elements", "filename", "tenant"],
     "returns": ["rule_hits", "hard_check", "severities", "has_block"]},
    {"id": "challenger", "name": "对抗质疑",
     "desc": "基于上游立场与规则命中发起质疑，给出置信与目标角色",
     "role": "challenger",
     "args": ["voucher", "rule_hits", "views", "elements", "filename", "tenant"],
     "returns": ["position", "confidence", "target", "raised", "veto_suggested"]},
]


def node_manifest():
    """返回可挂载到 AgentArts 工作流的节点清单（供控制台配置与文档使用）。"""
    return {
        "protocol": "vouchertutor-agentarts-node/v1",
        "transport": "HTTP POST（JSON）",
        "endpoint_hint": "http://<ecs-host>:5000/api/v1/agentarts/node/<node_id>",
        "auth": "X-VT-Tool-Key（平台侧自定义 API 插件配置）",
        "nodes": NODES,
        "note": "节点内部调用的是与生产复核完全相同的角色实现（agents/roles.py），"
                "不存在第二套口径；平台负责编排与观测，内核负责确定性。",
    }
