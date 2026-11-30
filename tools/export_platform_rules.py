# -*- coding: utf-8 -*-
"""把 77 条规则 + 上下文派生逻辑，导出成**自包含**的 Python 模块，供 AgentArts 代码节点使用。

为什么要自动生成而不是手抄：
  平台代码节点里不能 import 仓库模块，必须是一段独立可粘贴的代码。
  手抄必然走样，所以这里从 core/rules.py 与 data/rules.json **原样提取**源码片段，
  只在最外层补一个 main() 入口。

一致性保证（这件事的关键）：
  生成后用同一批输入分别跑「平台版」与「仓库引擎」，结果必须逐条相同。
  对拍脚本见 tools/platform_parity.py；不一致就不该上线。

用法：
    python tools/export_platform_rules.py            # 生成 platform_rules.py
    python tools/export_platform_rules.py --check    # 只报告规模，不写文件
"""
import argparse
import ast
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RULES_PY = os.path.join(ROOT, "core", "rules.py")
RULES_JSON = os.path.join(ROOT, "data", "rules.json")
OUT = os.path.join(ROOT, "data", "agentarts_native", "platform_rules.py")

# 需要原样搬运的顶层定义（顺序保持：常量在前，函数在后）
WANT_NAMES = [
    "CTX_DEFAULTS", "CTX_DERIVED", "OPTION_ALIASES",
    "FIRST_TIER_CITIES", "SECOND_TIER_CITIES", "_PM_LEVEL_MAP",
    "_SUMMARY_PLACEHOLDER", "_LAW_SUFFIX", "_DOC_SUFFIX",
    "_SCOPE_WILDCARD", "is_balanced", "normalize_options", "_derive_ctx",
    "_within_validity", "_parse_date", "SafeEval",
    "ensure_ctx", "build_ctx",
]


def extract(path, names):
    """按名字从源文件里切出顶层语句的原文（含可能的装饰器与前置注释）。"""
    src = open(path, encoding="utf-8").read()
    lines = src.split("\n")
    tree = ast.parse(src)
    spans = {}
    for node in tree.body:
        nm = None
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            nm = node.name
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            nm = node.targets[0].id
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            nm = node.target.id
        if nm in names:
            start = node.lineno - 1
            # 把紧邻的注释行一起带上，读代码的人需要它
            while start > 0 and lines[start - 1].strip().startswith("#"):
                start -= 1
            spans[nm] = "\n".join(lines[start:node.end_lineno])
    missing = [n for n in names if n not in spans]
    return spans, missing


def close_over(names):
    """从给定名字出发，递归找出它们在本文件里还依赖的其它顶层定义。

    手工列依赖一定漏（漏一个就 NameError 一次），所以这里做闭包。
    """
    src = open(RULES_PY, encoding="utf-8").read()
    tree = ast.parse(src)
    tops = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            tops[node.name] = node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            t = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if isinstance(t, ast.Name):
                tops[t.id] = node
    order, seen, queue = [], set(), list(names)
    while queue:
        nm = queue.pop(0)
        if nm in seen or nm not in tops:
            continue
        seen.add(nm)
        order.append(nm)
        for c in ast.walk(tops[nm]):
            if isinstance(c, ast.Name) and c.id in tops and c.id not in seen:
                queue.append(c.id)
    return order


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    seeds = [n for n in WANT_NAMES]
    order = close_over(seeds)
    spans, missing = extract(RULES_PY, order)
    if missing:
        print("!! core/rules.py 中找不到：", missing)
        print("   说明源码结构调整过，请先更新本脚本的 WANT_NAMES 再导出。")
        return 2

    rules = json.load(open(RULES_JSON, encoding="utf-8"))
    rules = rules if isinstance(rules, list) else rules.get("rules", [])
    # 只搬运判定需要的字段，去掉展示用文本以控制体积
    slim = [{"id": r["id"], "expr": r.get("expr", ""), "severity": r.get("severity", "warn"),
             "clause": r.get("clause", ""), "enabled": r.get("enabled", True),
             "weight": r.get("weight", 1.0), "version": r.get("version", 1),
             "valid_from": r.get("valid_from", ""), "valid_to": r.get("valid_to", "")}
            for r in rules]

    # 按闭包结果 order 拼接，不能用 WANT_NAMES —— 后加进来的依赖不在种子清单里
    body = "\n\n\n".join(spans[n] for n in order if n in spans)
    # 必须用 Python 字面量（True/False），json.dumps 产出的小写 true 在 Python 里是 NameError
    rules_literal = repr(slim)

    header = '''# -*- coding: utf-8 -*-
"""VoucherTutor 规则内核 · AgentArts 代码节点版（自动生成，勿手改）。

来源：core/rules.py + data/rules.json 的原文投影，由 tools/export_platform_rules.py 生成。
用途：在华为云 AgentArts 代码节点内执行全部 %d 条规则的判定，不依赖 ECS。

与仓库引擎的一致性由 tools/platform_parity.py 对拍保证；不一致即为缺陷。
"""

import json
import re
import ast
import datetime

RULES = %s


def evaluate(voucher, options=None):
    """对一张凭证跑全部规则，返回命中的规则列表（与仓库引擎同一结构）。"""
    ctx = build_ctx(voucher or {}, options=options or {})
    hits = []
    today = datetime.date.today()
    for r in RULES:
        if not r.get("enabled", True):
            continue
        # 与引擎 evaluate 对齐：准则生效区间之外不参与判定
        if not _within_validity(r, today):
            continue
        try:
            # 与引擎同一套安全求值：只允许比较/逻辑/算术/名称/常量
            ok = bool(SafeEval(ctx).ev(r["expr"]))
        except Exception:
            # 表达式求值失败属配置问题，不计入命中（与引擎一致）
            continue
        # 与 core/eval.py 同一口径：info 级只作提示，不计入命中
        if ok and r.get("severity") != "info":
            hits.append({"rule_id": r["id"], "severity": r["severity"],
                         "clause": r["clause"], "weight": r["weight"],
                         "version": r["version"]})
    sevs = [h["severity"] for h in hits]
    blocked = any(s in ("block", "high") for s in sevs)
    return {
        "rule_hits": hits,
        "rule_hit_ids": [h["rule_id"] for h in hits],
        "severities": sorted(set(sevs)),
        "has_block": blocked,
        "verdict": "reject" if blocked else ("flag" if hits else "accept"),
    }


def main(args: dict) -> dict:
    """AgentArts 代码节点入口。args["voucher"] 可为 dict 或 JSON 字符串。"""
    v = args.get("voucher") or {}
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            v = {}
    opt = args.get("options") or {}
    if isinstance(opt, str):
        try:
            opt = json.loads(opt)
        except Exception:
            opt = {}
    return evaluate(v, opt)
''' % (len(slim), rules_literal)

    payload = header + "\n\n" + body + "\n"
    size = len(payload)
    print("规则条数：%d" % len(slim))
    print("搬运定义（%d 个）：%s" % (len(order), ", ".join(order)))
    print("生成体积：%d 字符（%.1f KB）" % (size, size / 1024))

    if args.check:
        return 0

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(payload)
    print("已写入", os.path.relpath(OUT, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
