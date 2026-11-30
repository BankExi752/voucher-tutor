# -*- coding: utf-8 -*-
"""把导出的 platform_rules.py 改成**不依赖 ast/ eval** 的形态。

背景（2026-11-30 在 AgentArts 代码节点实测）：
  平台沙箱对内置函数有黑名单，`eval`、`ast.walk`、`hasattr` 全部被拦
  （报错形如 `Call to forbidden function is blocked: eval` /
   `Access to forbidden attribute is blocked: walk`）。
  因此原方案「SafeEval + ast 解析」在平台上跑不起来。

做法：
  77 条规则表达式没有任何函数调用，全部可以直接编译成 Python if 语句。
  本脚本把生成文件里的：
    · class SafeEval  —— 删除（不再需要）
    · evaluate() 的求值循环 —— 替换为预编译好的 if 语句序列
  其余派生逻辑（build_ctx 等）原样保留，因为它们只用到了平台允许的能力
  （isinstance / round / float / sorted / set / any / 推导式 / str / dict.get 等）。

一致性：改完后必须重新跑 tools/platform_parity.py，740 条全一致才算通过。

用法：
    python tools/export_platform_rules.py && python tools/patch_platform_noast.py
"""
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, "data", "agentarts_native", "platform_rules.py")
RULES_JSON = os.path.join(ROOT, "data", "rules.json")

import json

NAMES_TPL = """    ctx = build_ctx(voucher or {}, options=options or {})
%s    hits = []
    today = datetime.date.today()
%s"""

EVAL_TPL = '''def evaluate(voucher, options=None):
    """对一张凭证跑全部规则（预编译为 if 语句，不依赖 ast/eval）。"""
    ctx = build_ctx(voucher or {}, options=options or {})
%s    hits = []
    today = datetime.date.today()
%s
    sevs = [h["severity"] for h in hits]
    blocked = any(s in ("block", "high") for s in sevs)
    return {
        "rule_hits": hits,
        "rule_hit_ids": [h["rule_id"] for h in hits],
        "severities": sorted(set(sevs)),
        "has_block": blocked,
        "verdict": "reject" if blocked else ("flag" if hits else "accept"),
    }
'''


def main():
    src = open(TARGET, encoding="utf-8").read()

    rules = json.load(open(RULES_JSON, encoding="utf-8"))
    rules = rules if isinstance(rules, list) else rules.get("rules", [])

    # 1) 生成 if 序列
    lines = []
    n = 0
    for r in rules:
        if not r.get("enabled", True) or r.get("severity") == "info":
            continue
        expr = (r.get("expr") or "").strip()
        if not expr:
            continue
        try:
            compile("if " + expr + ": pass", "<rule>", "exec")
        except SyntaxError as ex:
            raise SystemExit("规则 %s 无法编译: %s" % (r["id"], ex))
        n += 1
        lines.append("    _r = M.get(%r)" % r["id"])
        lines.append("    if _r is not None and _within_validity(_r, today):")
        lines.append("        if %s:" % expr)
        lines.append("            hits.append({'rule_id': _r['id'], 'severity': _r['severity'],"
                     " 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0),"
                     " 'version': _r.get('version', 1)})")
    body = "\n".join(lines)

    # 1b) 变量解包：表达式直接引用变量名，必须把 ctx 展开为局部变量
    used = set()
    for r in rules:
        if not r.get("enabled", True) or r.get("severity") == "info":
            continue
        for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", r.get("expr") or ""):
            if w not in ("and", "or", "not", "in", "if", "else", "True", "False", "None"):
                used.add(w)
    _NL = chr(10)
    unpack = _NL.join("    %s = ctx.get('%s')" % (u, u) for u in sorted(used)) + _NL

    # 2) 删除 class SafeEval（从 "class SafeEval" 到下一个顶格 "def " 之前）
    m = re.search(r"(?m)^class SafeEval\b", src)
    if m:
        nxt = re.search(r"(?m)^def ", src[m.start():])
        end = m.start() + nxt.start() if nxt else len(src)
        src = src[:m.start()] + src[end:]

    # 3) 替换 evaluate 整个函数
    m = re.search(r"(?m)^def evaluate\(", src)
    if not m:
        raise SystemExit("找不到 evaluate()")
    nxt = re.search(r"(?m)^def ", src[m.start() + 1:])
    end = m.start() + 1 + nxt.start() if nxt else len(src)
    # 变量解包：表达式直接引用变量名，必须把 ctx 展开为同名局部变量
    used = set()
    for r in rules:
        if not r.get("enabled", True) or r.get("severity") == "info":
            continue
        for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", r.get("expr") or ""):
            if w not in ("and", "or", "not", "in", "if", "else", "True", "False", "None"):
                used.add(w)
    unpack = "".join("    %s = ctx.get('%s')\n" % (u, u) for u in sorted(used))

    src = src[:m.start()] + (EVAL_TPL % (unpack, body)) + "\n\n" + src[end:]

    # 4) RULES 字面量改名为 _RULES，并在 evaluate 之前建立按 id 索引的 M
    src = src.replace("RULES = ", "_RULES = ", 1)
    src = src.replace("\n\ndef evaluate(", "\n\nM = {r['id']: r for r in _RULES}\n\n\ndef evaluate(", 1)
    src = src.replace(
        '"""VoucherTutor 规则内核 · AgentArts 代码节点版（自动生成，勿手改）。',
        '"""VoucherTutor 规则内核 · AgentArts 代码节点版（自动生成，勿手改）。\n\n'
        '平台沙箱禁用 eval / ast.walk / hasattr，因此规则判定**预编译为 if 语句**，\n'
        '运行时不解析表达式、不调用 eval。', 1)

    src = src.replace("import ast" + chr(10), "")
    open(TARGET, "w", encoding="utf-8").write(src)
    print("已改写 %s" % os.path.relpath(TARGET, ROOT))
    print("参与判定的规则：%d 条" % n)
    print("体积：%d 字符" % len(src))
    # 自检：可执行代码里不得再出现 eval / ast.walk
    code_only = "\n".join(l for l in src.splitlines()
                          if not l.strip().startswith("#"))
    for bad in ("eval(compile", "ast.walk(", "= eval("):
        if bad in code_only:
            print("!! 仍含 %s" % bad)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
