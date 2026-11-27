#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3.7.2-fix3 测试：语义层确定性命中纳入 P1 + P1 reject 条件 block/high。

13 项断言，覆盖：
A. SEM- 非 info 命中进 P1（high/warn/block）
B. SEM- info 命中不进 P1
C. 原有判据不变（SEM-DUP*/R102/R028/R044/关键词/block）
D. P1 裁决：high 命中 -> reject（E144/E234 场景）
E. P1 裁决：仅 warn 命中 -> flag（E143/E231 场景不回归）
F. resolve 端到端：跨期>365 天票 -> reject
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("VT_ROOT") or os.path.abspath(os.path.join(HERE, ".."))
if not os.path.exists(os.path.join(ROOT, "core", "arbitration.py")):
    for up in range(3):
        ROOT = os.path.abspath(os.path.join(ROOT, ".."))
        if os.path.exists(os.path.join(ROOT, "core", "arbitration.py")):
            break
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from core import arbitration as A

PASS = FAIL = 0

def ok(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS  %s" % name)
    else:
        FAIL += 1
        print("FAIL  %s" % name)

def H(rid, sev, **kw):
    d = {"rule_id": rid, "severity": sev, "msg": kw.get("msg", ""), "basis": ""}
    d.update(kw)
    return d

# ---- A: SEM- 非 info 进 P1 ----
ok("A1 SEM-PERIOD high 进 P1", A._is_hard_hit(H("SEM-PERIOD", "high", msg="跨期 406 天")))
ok("A2 SEM-FX high 进 P1", A._is_hard_hit(H("SEM-FX", "high")))
ok("A3 SEM-PLACEHOLDER warn 进 P1", A._is_hard_hit(H("SEM-PLACEHOLDER", "warn")))
ok("A4 SEM-DUP-INVOICE block 进 P1", A._is_hard_hit(H("SEM-DUP-INVOICE", "block")))

# ---- B: info 不进 P1 ----
ok("B1 SEM-X info 不进 P1", not A._is_hard_hit(H("SEM-X", "info")))
ok("B2 R030 info 不进 P1", not A._is_hard_hit(H("R030", "info")))

# ---- C: 原判据不变 ----
ok("C1 R044 仍进 P1", A._is_hard_hit(H("R044", "warn")))
ok("C2 block 级 R 仍进 P1", A._is_hard_hit(H("R001", "block")))
ok("C3a warn 级普通 R 不进 P1", not A._is_hard_hit(H("R046", "warn", msg="测试规则命中")))
ok("C3b R046 住宿类关键词仍进 P1（旧判据保留）", A._is_hard_hit(H("R046", "warn", msg="住宿票未提供每晚单价")))

# ---- D/E: P1 裁决等级 ----
def p1_decision(hits):
    r = A.resolve(hits, [{"agent": "rulekeeper", "vote": "flag", "confidence": 0.9}],
                  {"rulekeeper": 1.5}, hard_check={"items": []})
    return r.get("decision")

ok("D1 仅 high 命中 -> reject", p1_decision([H("SEM-PERIOD", "high", msg="跨期 406 天")]) == "reject")
ok("D2 block+warn -> reject", p1_decision([H("R001", "block"), H("SEM-PLACEHOLDER", "warn")]) == "reject")
ok("E1 仅 warn 命中 -> flag", p1_decision([H("SEM-PERIOD", "warn", msg="跨期 120 天")]) == "flag")

# ---- F: resolve 端到端（E144 形态）----
r = A.resolve(
    [H("R030", "info"), H("R046", "warn"), H("SEM-PERIOD", "high", msg="票据日期 2023-05-10 与记账日期 2024-06-20 相差 406 天，超过 365 天")],
    [{"agent": "rulekeeper", "vote": "flag", "confidence": 0.9},
     {"agent": "tutor", "vote": "flag", "confidence": 0.7}],
    {"rulekeeper": 1.5, "tutor": 1.3}, hard_check={"items": []})
ok("F1 E144 形态端到端 -> reject", r.get("decision") == "reject")
ok("F2 P1 层留痕含 SEM-PERIOD", "SEM-PERIOD" in json_dumps(r) if (json_dumps := __import__("json").dumps) else False)

print("\nPASS=%d FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
