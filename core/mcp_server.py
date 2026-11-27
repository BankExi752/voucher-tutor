"""
core/mcp_server.py —— MCP（Model Context Protocol）服务端点。

背景：智果 AgentArts 的「自定义 API 插件 / MCP 网关」以 MCP 协议调用外部能力。
本模块把 VoucherTutor 的确定性内核包装成标准 MCP server，
让平台侧智能体（voucher-tutor）可以直接调用：
  tools/list    列出可用工具
  tools/call    调用工具（凭证复核 / 准则检索 / 科目推荐）
实现遵循 MCP 2025-03-26，纯标准库，无第三方依赖。
"""
import json
import time

import config

PROTOCOL_VERSION = "2025-03-26"
# 产品版本单一来源（config.PRODUCT_VERSION）。此处对外暴露给 MCP 客户端，
# 与 /api/v1/system/status、/api 根响应必须是同一个数字（判据 D）。
_SERVER_VERSION = getattr(config, "PRODUCT_VERSION", "unknown")

# 工具定义（对平台侧智能体可见的能力清单）
TOOLS = [
    {
        "name": "voucher_review",
        "description": "对一张财务凭证做质量复核：识别场景、按华为费用制度比对准则、"
                       "给出建议科目、问题清单与整改建议。返回结构化结论与多智能体协商轨迹。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "凭证摘要（照抄票据摘要，影响科目与场景判断）"},
                "amount": {"type": "number", "description": "凭证金额（元）"},
                "subject": {"type": "string", "description": "原填会计科目，如 管理费用"},
                "scene": {"type": "string", "description": "业务场景：expense / travel / purchase"},
                "lines": {"type": "array", "description": "分录行 [{summary,debit,credit}]",
                          "items": {"type": "object"}},
                "options": {"type": "object", "description": "票据要素补充（职级、城市级别、住宿单价等）"},
            },
            "required": ["summary", "amount"],
        },
    },
    {
        "name": "clause_search",
        "description": "按业务语言检索财务准则原文，例如「差旅费超标怎么办」。"
                       "返回准则编号、标题、正文切片与出处。",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "自然语言问题"}},
            "required": ["query"],
        },
    },
    {
        "name": "subject_recommend",
        "description": "推荐最可能正确的会计科目（Top-3），带判断路径说明。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "amount": {"type": "number"},
                "subject": {"type": "string"},
                "scene": {"type": "string"},
            },
            "required": ["summary"],
        },
    },
    {
        "name": "rulekeeper_check",
        "description": "规则校验节点（AgentArts 工作流用）：对一张凭证执行确定性规则与"
                       "语义常识校验，返回命中的规则编号、严重级与硬性校验结果。"
                       "**不做仲裁** —— 供平台工作流把仲裁与讲解编排为独立节点。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "凭证摘要"},
                "amount": {"type": "number"},
                "subject": {"type": "string", "description": "原填会计科目"},
                "scene": {"type": "string", "description": "expense / travel / purchase"},
                "lines": {"type": "array", "items": {"type": "object"}},
                "elements": {"type": "object",
                             "description": "平台抽取节点产出的票面要素（可选）"},
            },
            "required": ["summary", "amount"],
        },
    },
    {
        "name": "challenger_review",
        "description": "对抗质疑节点（AgentArts 工作流用）：基于上游规则命中与各角色立场"
                       "发起质疑，返回质疑理由、目标角色与是否建议否决。"
                       "必须先看到立场才能质疑 —— 把上游节点的产物作为参数传入。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "amount": {"type": "number"},
                "subject": {"type": "string"},
                "scene": {"type": "string"},
                "lines": {"type": "array", "items": {"type": "object"}},
                "rule_hits": {"type": "array", "items": {"type": "object"},
                              "description": "上游 rulekeeper_check 返回的 rule_hits"},
                "views": {"type": "object",
                          "description": "上游各角色立场 {role: {position, confidence}}"},
                "elements": {"type": "object"},
            },
            "required": ["summary", "amount"],
        },
    },
    {
        "name": "adversarial_probe",
        "description": "Challenger 专属工具：对凭证自动生成对抗变体（拆单/重复报销/"
                       "贴限/摘要泛化/无说明负数）并回放规则引擎与语义层，"
                       "返回每个变体的判定与本系统的逃逸盲区，用于质疑与压力测试。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "amount": {"type": "number"},
                "subject": {"type": "string"},
                "scene": {"type": "string"},
                "lines": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["summary", "amount"],
        },
    },
]


def _result_text(payload):
    """把内部结果转成 MCP 文本内容（同时保留结构化数据）。"""
    return json.dumps(payload, ensure_ascii=False, indent=2)


def handle(message, reviewer_fn, kb_search_fn, subject_fn):
    """处理一条 MCP 请求。

    reviewer_fn(payload) -> 复核结果 dict
    kb_search_fn(query)  -> 检索结果 dict
    subject_fn(payload)  -> 科目推荐 dict
    返回 MCP 响应 dict（JSON-RPC 风格）。
    """
    method = message.get("method", "")
    mid = message.get("id")
    params = message.get("params") or {}

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code, msg):
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": code, "message": msg}}

    if method == "initialize":
        return ok({
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "voucher-tutor-engine", "version": _SERVER_VERSION},
        })

    if method in ("notifications/initialized", "initialized"):
        return None      # 通知，不回响应

    if method == "ping":
        return ok({})

    if method == "tools/list":
        return ok({"tools": TOOLS})

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            if name == "voucher_review":
                data = reviewer_fn(args)
                return ok({"content": [{"type": "text", "text": _result_text(data)}],
                           "structuredContent": data, "isError": False})
            if name == "clause_search":
                data = kb_search_fn(args.get("query", ""))
                return ok({"content": [{"type": "text", "text": _result_text(data)}],
                           "structuredContent": data, "isError": False})
            if name == "subject_recommend":
                data = subject_fn(args)
                return ok({"content": [{"type": "text", "text": _result_text(data)}],
                           "structuredContent": data, "isError": False})
            if name == "rulekeeper_check":
                from core import roles_api as _ra
                data = _ra.rulekeeper_node(
                    {"amount": args.get("amount", 0), "subject": args.get("subject", ""),
                     "scene": args.get("scene", "expense"), "summary": args.get("summary", ""),
                     "lines": args.get("lines") or []},
                    elements=args.get("elements"),
                    filename=args.get("filename", ""),
                    tenant=args.get("tenant_id", "tenant_demo"))
                return ok({"content": [{"type": "text", "text": _result_text(data)}],
                           "structuredContent": data, "isError": False})
            if name == "challenger_review":
                from core import roles_api as _ra
                data = _ra.challenger_node(
                    {"amount": args.get("amount", 0), "subject": args.get("subject", ""),
                     "scene": args.get("scene", "expense"), "summary": args.get("summary", ""),
                     "lines": args.get("lines") or []},
                    rule_hits=args.get("rule_hits"),
                    views=args.get("views"),
                    elements=args.get("elements"),
                    filename=args.get("filename", ""),
                    tenant=args.get("tenant_id", "tenant_demo"))
                return ok({"content": [{"type": "text", "text": _result_text(data)}],
                           "structuredContent": data, "isError": False})
            if name == "adversarial_probe":
                from core import adversarial as _adv
                data = _adv.probe(args)
                return ok({"content": [{"type": "text", "text": _result_text(data)}],
                           "structuredContent": data, "isError": False})
            return err(-32602, "未知工具：%s" % name)
        except Exception as e:
            return ok({"content": [{"type": "text", "text": "调用失败：%s" % str(e)[:200]}],
                       "isError": True})

    if method == "resources/list":
        return ok({"resources": []})

    if method == "prompts/list":
        return ok({"prompts": []})

    return err(-32601, "不支持的方法：%s" % method)


def batch_handle(messages, reviewer_fn, kb_search_fn, subject_fn):
    """批量（JSON-RPC batch）处理。"""
    out = []
    for m in (messages or []):
        r = handle(m, reviewer_fn, kb_search_fn, subject_fn)
        if r is not None:
            out.append(r)
    return out


def tools_manifest():
    """供前端/文档展示的工具清单。"""
    return {"protocol_version": PROTOCOL_VERSION, "tools": TOOLS,
            "server": {"name": "voucher-tutor-engine", "version": _SERVER_VERSION},
            "generated_at": time.time()}
