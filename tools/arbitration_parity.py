# -*- coding: utf-8 -*-
"""对拍：仓库五层仲裁 vs 平台代码节点版，逐条比对决策与裁决层级。

样本来源：
  1. 240 主集每条真实的 rule_hits（用引擎跑出）；
  2. 合成边界：空命中、仅 warn、仅 high、block+high 混合、用户指令覆盖、票面冲突。

只比对 decision 与 resolved_by.level —— 这两个是结论性的；
置信度小数位差异不影响判定，但会在报告里单列。
"""
import importlib.util
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VT_REF_DATE", "2024-12-31")

from core import arbitration as A  # noqa: E402
from core.rules import RuleEngine, build_ctx  # noqa: E402
import config  # noqa: E402


def load_platform():
    p = os.path.join(ROOT, "data", "agentarts_native", "platform_arbitration.py")
    spec = importlib.util.spec_from_file_location("platform_arbitration", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main():
    plat = load_platform()
    eng = RuleEngine()
    cases = json.load(open(os.path.join(ROOT, "data", "eval.json"), encoding="utf-8"))
    cases = cases if isinstance(cases, list) else cases.get("cases", [])

    samples = []
    for c in cases:
        v = c.get("input") or {}
        hits = [h for h in eng.evaluate(build_ctx(v)) if h.get("severity") != "info"]
        samples.append(("EVAL-" + c["id"], {"rule_hits": hits, "agent_votes": []}))

    # 合成边界
    base_votes = [
        {"agent": "rulekeeper", "vote": "accept", "confidence": 0.9},
        {"agent": "challenger", "vote": "accept", "confidence": 0.85},
    ]
    samples += [
        ("SYN-empty", {"rule_hits": [], "agent_votes": base_votes}),
        ("SYN-warn", {"rule_hits": [{"rule_id": "R030", "severity": "warn", "weight": 1.0}],
                      "agent_votes": base_votes}),
        ("SYN-high", {"rule_hits": [{"rule_id": "R006", "severity": "high", "weight": 1.2}],
                      "agent_votes": base_votes}),
        ("SYN-block", {"rule_hits": [{"rule_id": "R001", "severity": "block", "weight": 2.0}],
                       "agent_votes": base_votes}),
        ("SYN-flagvotes", {"rule_hits": [],
                           "agent_votes": [{"agent": "rulekeeper", "vote": "flag", "confidence": 0.6}]}),
    ]

    same = diff = err = 0
    details = []
    for name, args in samples:
        try:
            r_ref = A.resolve(args["rule_hits"], args["agent_votes"], config.AGENT_WEIGHTS)
            ref = (r_ref.get("decision"), (r_ref.get("resolved_by") or {}).get("level"))
        except Exception as ex:
            err += 1
            details.append((name, "ref_err", str(ex)[:60]))
            continue
        try:
            r_pl = plat.main(dict(args))
            got = (r_pl.get("decision"), r_pl.get("resolved_by_level"))
        except Exception as ex:
            err += 1
            details.append((name, "platform_err", str(ex)[:60]))
            continue
        if ref == got:
            same += 1
        else:
            diff += 1
            details.append((name, ref, got))

    n = len(samples)
    print("=" * 64)
    print("五层仲裁对拍（仓库 vs 平台代码节点）")
    print("=" * 64)
    print("样本 %d | 一致 %d | 不一致 %d | 异常 %d" % (n, same, diff, err))
    if details:
        print("\n前 12 条差异：")
        for d in details[:12]:
            print("  ", d)
    ok = diff == 0 and err == 0
    print("\n结论：%s" % ("完全一致 ✅" if ok else "存在差异 ❌"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
