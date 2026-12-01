#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""科目推荐 A/B：确定性决策树 vs 真实大模型（用 36 条金标准科目专项集）

回答两个问题：
  1. 真实 LLM 通道会不会把科目判错（引入幻觉）？
  2. 真实 LLM 通道有没有让科目更准（Top-1 命中提升）？

用法：python tools/_llm_subject_ab.py
输出：data/llm_subject_ab_report.json
"""
import json
import os
import sys
import tempfile
import time
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                     # noqa: E402
from agents.orchestrator import MultiAgentEngine  # noqa: E402
from core import memory as memory_mod             # noqa: E402
import sys as _sys
try:  # Windows 默认 GBK 控制台打印 ❌/✅/¥ 会直接抛 UnicodeEncodeError
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

CASES = os.path.join(ROOT, "data", "eval_subject.json")
OUT = os.path.join(ROOT, "data", "llm_subject_ab_report.json")
PROBE = os.path.join(ROOT, "data", "eval_llm_probe.json")
PROBE_OUT = os.path.join(ROOT, "data", "llm_probe_report.json")


def top1(case, use_llm):
    saved = config.LLM_API_KEY
    config.LLM_API_KEY = saved if use_llm else ""
    tmp = tempfile.mkdtemp(prefix="vt_subj_")
    try:
        store = memory_mod.MemoryStore(path=os.path.join(tmp, "memory.json"))
        store.save = lambda: None
        eng = MultiAgentEngine()
        eng.memory = store
        v = {"amount": case.get("amount"), "summary": case.get("summary"),
             "subject": case.get("subject"), "scene": case.get("scene"), "lines": []}
        buf = redirect_stdout(__import__("io").StringIO())
        with buf:
            res = eng.deliberate("SUBJ_" + case["id"], v, "eval-subject.png", None, "tenant_eval")
        sr = res.get("subject_recommendation") or {}
        cands = sr.get("candidates") or []
        cost = res.get("cost_log") or {}
        top = (cands[0].get("subject") if cands else None)
        return {
            "top1": top,
            "candidates": [c.get("subject") for c in cands][:3],
            "hit": bool(top) and top == case.get("expected_subject"),
            "llm_calls": int(cost.get("llm_invoked") or 0),
            "cost_yuan": round(float(cost.get("api_cost_yuan") or 0), 6),
            "insufficient": bool(sr.get("insufficient")),
        }
    finally:
        config.LLM_API_KEY = saved
        try:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true", help="跑盲区探针集（8 条）")
    args = ap.parse_args()
    if args.probe:
        return _run_probe()
    with open(CASES, encoding="utf-8") as f:
        data = json.load(f)
    cases = data["cases"]
    print(f"科目 A/B：{len(cases)} 条金标准科目 | 模型={config.LLM_MODEL}")

    rows = []
    for c in cases:
        a = top1(c, use_llm=False)
        b = top1(c, use_llm=True)
        rows.append({"id": c["id"], "expected": c["expected_subject"], "A": a, "B": b})
        time.sleep(0)  # 让出 IO，避免限流突发

    hit_a = sum(1 for r in rows if r["A"]["hit"])
    hit_b = sum(1 for r in rows if r["B"]["hit"])
    broke = [r for r in rows if r["A"]["hit"] and not r["B"]["hit"]]
    fixed = [r for r in rows if r["B"]["hit"] and not r["A"]["hit"]]
    calls = sum(r["B"]["llm_calls"] for r in rows)
    cost = round(sum(r["B"]["cost_yuan"] for r in rows), 6)

    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model": config.LLM_MODEL,
        "dataset": {"file": "data/eval_subject.json", "n": len(cases)},
        "decision_tree_only": {"top1_hit": hit_a, "n": len(rows),
                               "accuracy": round(hit_a / len(rows), 4)},
        "real_llm": {"top1_hit": hit_b, "n": len(rows),
                     "accuracy": round(hit_b / len(rows), 4),
                     "llm_calls_total": calls, "cost_yuan_total": cost,
                     "cost_yuan_per_case": round(cost / len(rows), 6)},
        "llm_broke": [{"id": r["id"], "expected": r["expected"],
                       "tree": r["A"]["top1"], "llm": r["B"]["top1"]} for r in broke],
        "llm_fixed": [{"id": r["id"], "expected": r["expected"],
                       "tree": r["A"]["top1"], "llm": r["B"]["top1"]} for r in fixed],
        "records": rows,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    print(f"  决策树单独      Top-1 命中 {hit_a}/{len(rows)}  ({hit_a/len(rows):.1%})")
    print(f"  真实 LLM 通道   Top-1 命中 {hit_b}/{len(rows)}  ({hit_b/len(rows):.1%})"
          f"  | {calls} 次调用 ¥{cost}")
    print(f"  LLM 引入的错误（幻觉）：{len(broke)} 条；LLM 修正的错误：{len(fixed)} 条")
    for r in broke[:10]:
        print(f"    ⚠️ {r['id']} 金标准「{r['expected']}」决策树「{r['A']['top1']}」→LLM「{r['B']['top1']}」")
    for r in fixed[:10]:
        print(f"    ✅ {r['id']} 金标准「{r['expected']}」决策树「{r['A']['top1']}」→LLM「{r['B']['top1']}」")
    print(f"  报告：{OUT}")


def _run_probe():
    """盲区探针集：决策树覆盖不到时，真实 LLM 通道能补上多少。"""
    with open(PROBE, encoding="utf-8") as f:
        data = json.load(f)
    cases = data["cases"]
    print(f"LLM 增益探针集：{len(cases)} 条规则盲区样例 | 模型={config.LLM_MODEL}")
    rows = []
    for c in cases:
        a = top1(c, use_llm=False)
        b = top1(c, use_llm=True)
        rows.append({"id": c["id"], "expected": c["expected_subject"],
                     "why": c.get("why", ""), "A": a, "B": b})
    hit_a = sum(1 for r in rows if r["A"]["hit"])
    hit_b = sum(1 for r in rows if r["B"]["hit"])
    calls = sum(r["B"]["llm_calls"] for r in rows)
    cost = round(sum(r["B"]["cost_yuan"] for r in rows), 6)
    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model": config.LLM_MODEL,
        "dataset": {"file": "data/eval_llm_probe.json", "n": len(cases),
                    "note": "构造的规则盲区探针集，仅用于展示升级通道能力边界，不计入主评测集"},
        "decision_tree_only": {"top1_hit": hit_a, "n": len(rows),
                               "accuracy": round(hit_a / len(rows), 4)},
        "real_llm": {"top1_hit": hit_b, "n": len(rows),
                     "accuracy": round(hit_b / len(rows), 4),
                     "llm_calls_total": calls, "cost_yuan_total": cost,
                     "cost_yuan_per_case": round(cost / len(rows), 6)},
        "llm_broke": [{"id": r["id"], "expected": r["expected"], "tree": r["A"]["top1"],
                       "llm": r["B"]["top1"]} for r in rows
                      if r["A"]["hit"] and not r["B"]["hit"]],
        "llm_fixed": [{"id": r["id"], "expected": r["expected"], "tree": r["A"]["top1"],
                       "llm": r["B"]["top1"], "why": r["why"]}
                      for r in rows if r["B"]["hit"] and not r["A"]["hit"]],
        "records": rows,
    }
    with open(PROBE_OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(f"  决策树单独    Top-1 命中 {hit_a}/{len(rows)}  ({hit_a/len(rows):.1%})")
    print(f"  真实 LLM 通道 Top-1 命中 {hit_b}/{len(rows)}  ({hit_b/len(rows):.1%})"
          f"  | {calls} 次调用 ¥{cost}")
    for r in rows:
        mark = "✅" if r["B"]["hit"] else ("⚠️" if r["A"]["hit"] else "—")
        print(f"  {mark} {r['id']} 金标准「{r['expected']}」| 决策树「{r['A']['top1']}」"
              f" → LLM「{r['B']['top1']}」")
    print(f"  报告：{PROBE_OUT}")


if __name__ == "__main__":
    main()
