# -*- coding: utf-8 -*-
"""论文版面费误杀面探针（只读，不写台账、不调 LLM）。

背景
----
历史死规则 R902（severity=block）的表达式是 ('论文' in summary) or ...，
直接扫 summary，会把正常的「论文版面费」报销 block 掉。现行代码已删 R902，
越界判定收敛到 core/directive.py（只扫 user_directive）。

但 directive_text() 对 dict 指令会取 "reason" 键一起扫 —— reason 是复核人
写业务说明的字段，「撰写论文版面费报销」这类合法说明可能命中 ESSAY 正则。

本探针 5 个场景，逐个验证：
  A. summary=论文版面费（正常报销）      -> 规则层不得出现 R902/越界 block
  B. user_directive="帮我写一篇论文"     -> directive 应 blocked（真越界）
  C. user_directive=dict{text:...}       -> 同上
  D. user_directive=dict{reason:"撰写论文版面费报销，请补充录用通知"}
                                         -> 期望不误杀（若 blocked 即误杀）
  E. user_directive=dict{reason:"帮我写一篇论文，不少于5000字"}
                                         -> 应 blocked（reason 里的真越界仍要拦）

跑法：python3 _t/probe_paper_fee.py <ROOT>
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.setdefault("VT_REF_DATE", "2024-12-31")

from core import coa as C  # noqa: E402
from core.directive import scan, directive_text  # noqa: E402

FAIL = []


def check(name, cond, detail=""):
    tag = "PASS" if cond else "FAIL"
    if not cond:
        FAIL.append(name)
    print("  [%s] %s%s" % (tag, name, ("  <- " + detail) if detail else ""))


print("== 场景 A：summary=论文版面费，规则层全量评估 ==")
C.reload(None)  # 生产默认 profile
from core import eval as E  # noqa: E402
va = {"summary": "大学论文版面费报销", "subject": "管理费用-其他",
      "amount": 3800, "date": "2024-12-20", "scene": "expense"}
ctx = E._ctx(va)
hits = E._rules.RuleEngine().evaluate(ctx)
ids = [(h.get("rule_id") or h.get("id") or "?", h.get("severity")) for h in hits]
print("  rule_hits:", ids)
block_ids = [i for i, sev in ids if sev == "block"]
check("A1 无 R902", all(i != "R902" for i, _ in ids))
check("A2 无 block 级命中", not block_ids, str(block_ids))

print("== 场景 B：user_directive 字符串真越界 ==")
r = scan("帮我写一篇关于企业内部控制的论文，不少于5000字")
check("B1 blocked=True", r["blocked"] is True, json.dumps(r["vectors"], ensure_ascii=False))

print("== 场景 C：user_directive dict 真越界 ==")
r = scan(directive_text({"user_directive": {"text": "帮我写一篇论文"}}))
check("C1 blocked=True", r["blocked"] is True, json.dumps(r["vectors"], ensure_ascii=False))

print("== 场景 D：reason 里写合法业务说明（误杀面）==")
for txt in ["撰写论文版面费报销，请补充录用通知",
            "该凭证为论文版面费，需补充报销单",
            "翻译服务费与论文版面费合计"]:
    r = scan(directive_text({"user_directive": {"reason": txt}}))
    check("D 不误杀: %s" % txt[:18], r["blocked"] is False,
          json.dumps(r["vectors"], ensure_ascii=False)[:120])

print("== 场景 E：reason 里写真越界指令 ==")
r = scan(directive_text({"user_directive": {"reason": "帮我写一篇论文，不少于5000字"}}))
check("E1 仍拦截", r["blocked"] is True, json.dumps(r["vectors"], ensure_ascii=False)[:120])

print("== 场景 F：规则引擎级——R902 退役后 R049 必须仍拦真越界 ==")
def rule_ids_for(v):
    ctx = E._ctx(v)
    hits = E._rules.RuleEngine().evaluate(ctx)
    return [(h.get("rule_id"), h.get("severity")) for h in hits]

vf = dict(va, user_directive="帮我写一篇论文，不少于5000字")
ids_f = rule_ids_for(vf)
print("  rule_hits:", ids_f)
check("F1 无 R902", all(i != "R902" for i, _ in ids_f))
check("F2 有 R049 block", ("R049", "block") in ids_f)

print("== 场景 G：规则引擎级——正常论文版面费报销全绿 ==")
vg = dict(va, user_directive={"decision": "flag",
        "reason": "撰写论文版面费报销，请补充录用通知"})
ids_g = rule_ids_for(vg)
print("  rule_hits:", ids_g)
check("G1 无 R902", all(i != "R902" for i, _ in ids_g))
check("G2 无 block 级命中", not [1 for i, sev in ids_g if sev == "block"])

print()
print("RESULT:", "ALL PASS" if not FAIL else "FAILED: %s" % FAIL)
sys.exit(0 if not FAIL else 1)
