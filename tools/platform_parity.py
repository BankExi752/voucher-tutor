# -*- coding: utf-8 -*-
"""对拍：平台版规则内核 vs 仓库引擎，逐条比对结论。

为什么必须有这一步：
  平台代码节点是**第二份实现**（源码投影），一旦两边结果不同，
  说明投影过程丢失或改写了逻辑。这种错误不会在单一用例上暴露，
  只有全量对拍才能发现。

用法：
    python tools/platform_parity.py            # 240 主集
    python tools/platform_parity.py --expanded # 500 条扩展集
"""
import argparse
import importlib.util
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VT_REF_DATE", "2024-12-31")


def load_platform():
    p = os.path.join(ROOT, "data", "agentarts_native", "platform_rules.py")
    spec = importlib.util.spec_from_file_location("platform_rules", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--expanded", action="store_true")
    args = ap.parse_args()

    from core.rules import RuleEngine, build_ctx
    eng = RuleEngine()
    plat = load_platform()

    path = os.path.join(ROOT, "data", "eval_expanded.json" if args.expanded else "eval.json")
    data = json.load(open(path, encoding="utf-8"))
    cases = data if isinstance(data, list) else (data.get("cases") or [])

    same = diff = err = 0
    diffs = []
    for c in cases:
        v = dict(c.get("input") or {})
        try:
            # 与 core/eval.py 同一链路：build_ctx 派生 -> evaluate -> 去掉 info
            e_hits = {h.get("rule_id") for h in eng.evaluate(build_ctx(v))
                      if h.get("severity") != "info"}
        except Exception as ex:
            err += 1
            diffs.append((c["id"], "engine_error", str(ex)[:60]))
            continue
        try:
            p_hits = set(plat.main({"voucher": v}).get("rule_hit_ids") or [])
        except Exception as ex:
            err += 1
            diffs.append((c["id"], "platform_error", str(ex)[:60]))
            continue
        if e_hits == p_hits:
            same += 1
        else:
            diff += 1
            diffs.append((c["id"], sorted(e_hits - p_hits), sorted(p_hits - e_hits)))

    n = len(cases)
    print("=" * 66)
    print("规则内核对拍（仓库引擎 vs 平台代码节点版）")
    print("=" * 66)
    print("样本 %d | 命中集合完全一致 %d | 不一致 %d | 异常 %d" % (n, same, diff, err))
    if diffs:
        print("\n前 15 条差异：")
        for d in diffs[:15]:
            print("  ", d)
    ok = (diff == 0 and err == 0)
    print("\n结论：%s" % ("完全一致 ✅" if ok else "存在差异 ❌"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
