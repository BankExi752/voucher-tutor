# -*- coding: utf-8 -*-
"""把五层仲裁导出成自包含模块，供 AgentArts 代码节点使用。

与规则内核导出（tools/export_platform_rules.py）同一思路：
  从 core/arbitration.py 与 core/nexent.py 原样切出函数源码，
  内联 config.AGENT_WEIGHTS，去掉 config / nexent 的模块级 import，
  生成一段可整体粘贴进平台代码节点的代码。

为什么仲裁可以搬而不用重写：
  resolve() 的输入全是参数（rule_hits / agent_votes / weights / hard_check /
  user_directive / evidence_conflict），不读进程内状态，也不访问数据库。
  唯一的外部依赖是 config.AGENT_WEIGHTS（可内联）与 nexent.arbitrate（纯函数，可切源码）。

一致性：导出后必须跑 tools/arbitration_parity.py 对拍，
  用同一批输入分别跑仓库版与平台版，决策与裁决轨迹必须完全一致。

用法：
    python tools/export_platform_arbitration.py
"""
import ast
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARB = os.path.join(ROOT, "core", "arbitration.py")
NEX = os.path.join(ROOT, "core", "nexent.py")
OUT = os.path.join(ROOT, "data", "agentarts_native", "platform_arbitration.py")

# 需要原样搬运的顶层定义
SEEDS = ["LEVELS", "SAFETY_ZH", "USER_ZH", "CONFLICT_ZH", "resolve", "arbitrate"]

# 未知场景兜底层单独成模块，也要一并搬进平台节点，
# 否则导出的代码跑起来会因缺 _unknown_scene_fallback 而 NameError。
FALLBACK_MODULE = os.path.join(ROOT, "core", "unknown_scene_fallback.py")
FALLBACK_NAMES = ["BUSINESS_KEYWORDS", "SCENE_GROUPS", "_text_of", "detect", "apply"]


def top_map(path):
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    lines = src.split("\n")
    m = {}
    for node in tree.body:
        nm = None
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            nm = node.name
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            t = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if isinstance(t, ast.Name):
                nm = t.id
        if nm:
            start = node.lineno - 1
            while start > 0 and lines[start - 1].strip().startswith("#"):
                start -= 1
            m[nm] = "\n".join(lines[start:node.end_lineno])
    return m, tree


def close_over(seed_maps, names):
    """递归收集依赖：给定若干 {名字: 源码} 映射，找出 seeds 还依赖谁。"""
    all_names = {}
    for d in seed_maps:
        all_names.update(d)
    order, seen, queue = [], set(), list(names)
    while queue:
        nm = queue.pop(0)
        if nm in seen or nm not in all_names:
            continue
        seen.add(nm)
        order.append(nm)
        try:
            tree = ast.parse(all_names[nm])
        except SyntaxError:
            continue
        for c in ast.walk(tree):
            if isinstance(c, ast.Name) and c.id in all_names and c.id not in seen:
                queue.append(c.id)
    return order


def main():
    arb_map, _ = top_map(ARB)
    nex_map, _ = top_map(NEX)
    fb_src = open(FALLBACK_MODULE, encoding="utf-8").read()
    fb_map, _ = top_map(FALLBACK_MODULE)
    missing = [n for n in SEEDS if n not in arb_map and n not in nex_map]
    if missing:
        raise SystemExit("core/arbitration.py 缺定义：%s" % missing)

    order = close_over([arb_map, nex_map], SEEDS)
    fb_order = close_over([fb_map], FALLBACK_NAMES)
    # 按依赖深度排序：被依赖的定义必须在前（拓扑排序，失败则保持原序）
    def _deps(nm):
        try:
            t = ast.parse(arb_map.get(nm) or nex_map.get(nm) or "")
        except SyntaxError:
            return []
        return [c.id for c in ast.walk(t) if isinstance(c, ast.Name) and c.id in order and c.id != nm]
    ordered, visiting = [], set()
    def _place(nm):
        if nm in ordered or nm in visiting:
            return
        visiting.add(nm)
        for d in _deps(nm):
            _place(d)
        visiting.discard(nm)
        if nm not in ordered:
            ordered.append(nm)
    for nm in order:
        _place(nm)
    missing2 = [n for n in order if n not in ordered]
    if missing2:
        ordered.extend(missing2)
    order = ordered

    # nexent 的函数改名 arbitrate → _nexent_arbitrate，避免与平台内置名冲突
    parts = []
    for n in order:
        src = arb_map.get(n) or nex_map.get(n)
        # resolve 里通过 _nexent.arbitrate 调用，统一改为直接调用内联函数
        src = src.replace("_nexent.arbitrate(", "_nexent_arbitrate(")
        # config 常量内联（平台节点无 config 模块）
        src = src.replace("config.REJECT_CONFIDENCE_THRESHOLD", "REJECT_CONFIDENCE_THRESHOLD")
        src = src.replace("config.AGENT_WEIGHTS", "AGENT_WEIGHTS")
        if n == "arbitrate" and "def arbitrate(" in src:
            src = src.replace("def arbitrate(", "def _nexent_arbitrate(", 1)
            src = src.replace(" arbitrate(", " _nexent_arbitrate(")
        parts.append("# ---- %s ----\n%s" % (n, src))

    # ---- 未知场景兜底层 ----
    # 它在 core/unknown_scene_fallback.py（独立模块），resolve 里以
    # `_unknown_scene_fallback.apply(...)` 调用，这里生成同名命名空间替身，
    # 否则平台节点跑起来会 NameError。
    for n in fb_order:
        parts.append("# ---- fallback.%s ----\n%s" % (n, fb_map[n]))
    parts.append("\n".join([
        "# ---- fallback 命名空间 ----",
        "class _UnknownSceneFallback:",
        "    BUSINESS_KEYWORDS = BUSINESS_KEYWORDS",
        "    SCENE_GROUPS = SCENE_GROUPS",
        "    detect = staticmethod(detect)",
        "    apply = staticmethod(apply)",
        "",
        "_unknown_scene_fallback = _UnknownSceneFallback()",
    ]))

    body = "\n\n\n".join(parts)

    # 权重内联
    sys.path.insert(0, ROOT)
    import config
    weights = config.AGENT_WEIGHTS
    rej_thr = config.REJECT_CONFIDENCE_THRESHOLD

    header = '''# -*- coding: utf-8 -*-
"""VoucherTutor 五层仲裁 · AgentArts 代码节点版（自动生成，勿手改）。

来源：core/arbitration.py 的 resolve() + core/nexent.py 的 arbitrate()，原文投影。
依赖：全部为入参，不读进程内状态；AGENT_WEIGHTS 已内联。
一致性：由 tools/arbitration_parity.py 对拍保证。

平台沙箱注意：本文件不使用 eval / ast / hasattr。
"""
import math

AGENT_WEIGHTS = %r
REJECT_CONFIDENCE_THRESHOLD = %r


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
''' % (weights, rej_thr)

    payload = header + "\n\n" + body + "\n"
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(payload)
    print("搬运定义（%d 个）：%s" % (len(order), ", ".join(order)))
    print("生成体积：%d 字符（%.1f KB）" % (len(payload), len(payload) / 1024))
    print("已写入", os.path.relpath(OUT, ROOT))


if __name__ == "__main__":
    main()
