#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LLM 通道 A/B 评测：确定性降级通道 vs 真实大模型通道（同一 240 条评测集）

背景：此前对外口径是"配置 Key 后真实调用零改动生效"——那是**声明**，不是数据。
本脚本把声明变成数据：同一批票、同一套引擎、同一份记忆种子，跑两遍：
  通道A（确定性）：LLM_API_KEY 置空 -> 升级决策触发时走确定性降级通道
  通道B（真实 LLM）：LLM_API_KEY 生效 -> 边界票真正升级到大模型
然后逐条比对：谁判对了、谁被 LLM 带偏（幻觉引入的新错误）、成本与耗时差多少。

用法：
    python tools/_llm_ab_eval.py                # 全量 240 条
    python tools/_llm_ab_eval.py --limit 60      # 快跑前 60 条
    python tools/_llm_ab_eval.py --only-boundary # 只跑规则覆盖不足的边界票

输出：data/llm_ab_report.json（含逐条明细）
"""
import argparse
import io
import json
import os
import sys
import tempfile
import time
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                    # noqa: E402
from agents.orchestrator import MultiAgentEngine  # noqa: E402
from core import memory as memory_mod            # noqa: E402
from core import eval as eval_mod                # noqa: E402
import sys as _sys
try:  # Windows 默认 GBK 控制台打印 ❌/✅/¥ 会直接抛 UnicodeEncodeError
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

EVAL_PATH = os.path.join(ROOT, "data", "eval.json")
OUT_PATH = os.path.join(ROOT, "data", "llm_ab_report.json")


def _run_case(case, use_llm):
    """跑一条样例，返回 (decision, cost, latency, llm_calls, subject_cands)。"""
    saved_key = config.LLM_API_KEY
    config.LLM_API_KEY = saved_key if use_llm else ""
    tmpdir = tempfile.mkdtemp(prefix="vt_ab_")
    try:
        store = memory_mod.MemoryStore(path=os.path.join(tmpdir, "memory.json"))
        store.save = lambda: None
        mc = (case.get("input") or {}).get("memory_context")
        tenant = "tenant_eval"
        if isinstance(mc, dict) and mc:
            try:
                tenant = eval_mod._eval_seed_memory(store, mc) or tenant
            except Exception:
                pass
        eng = MultiAgentEngine()
        eng.memory = store
        buf = io.StringIO()
        t0 = time.time()
        with redirect_stdout(buf):
            res = eng.deliberate("AB_" + case["id"], case.get("input") or {},
                                 "eval-case.png", None, tenant)
        lat = int((time.time() - t0) * 1000)
        cost = res.get("cost_log") or {}
        sr = res.get("subject_recommendation") or {}
        cands = [c.get("subject") for c in (sr.get("candidates") or [])][:3]
        return {
            "decision": res.get("decision"),
            "cost_yuan": round(float(cost.get("api_cost_yuan") or 0), 6),
            "llm_calls": int(cost.get("llm_invoked") or 0),
            "degraded_calls": sum(1 for c in (cost.get("calls") or []) if c.get("degraded")),
            "latency_ms": lat,
            "llm_used": bool(sr.get("llm_used")),
            "short_circuited": bool(sr.get("llm_short_circuited")),
            "subject_candidates": cands,
            "rule_hits": sorted({h.get("rule_id") for h in (res.get("rule_hits") or [])}),
        }
    finally:
        config.LLM_API_KEY = saved_key
        try:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception:
            pass


def _metrics(records, cases):
    golds = {c["id"]: c["expected"] for c in cases}
    n = len(records) or 1
    ok = sum(1 for r in records if r["decision"] == golds.get(r["id"]))
    tp = fp = fn = 0
    for r in records:
        p, g = r["decision"], golds.get(r["id"])
        if p == "reject" and g == "reject":
            tp += 1
        elif p == "reject" and g != "reject":
            fp += 1
        elif p != "reject" and g == "reject":
            fn += 1
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    return {
        "n": len(records),
        "accuracy": round(ok / n, 4),
        "precision_reject": round(prec, 4),
        "recall_reject": round(rec, 4),
        "f1_reject": round(f1, 4),
        "llm_calls_total": sum(r["llm_calls"] for r in records),
        "llm_tickets": sum(1 for r in records if r["llm_calls"] > 0),
        "cost_yuan_total": round(sum(r["cost_yuan"] for r in records), 6),
        "cost_yuan_per_ticket": round(sum(r["cost_yuan"] for r in records) / n, 6),
        "latency_ms_avg": int(sum(r["latency_ms"] for r in records) / n),
        "latency_ms_max": max([r["latency_ms"] for r in records] or [0]),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only-boundary", action="store_true")
    args = ap.parse_args()

    with open(EVAL_PATH, encoding="utf-8") as f:
        cases = json.load(f)
    if args.only_boundary:
        cases = [c for c in cases if c.get("tier") in ("L4", "L5") or c.get("klass") == "boundary"]
    if args.limit:
        cases = cases[: args.limit]

    print(f"LLM 通道 A/B 评测：{len(cases)} 条 | 真实模型 = {config.LLM_MODEL} @ {config.LLM_BASE_URL}")
    print("  通道A = 确定性降级通道（无 Key）   通道B = 真实大模型通道\n")

    rec_a, rec_b = [], []
    t0 = time.time()
    for i, c in enumerate(cases, 1):
        rec_a.append({"id": c["id"], **_run_case(c, use_llm=False)})
        rec_b.append({"id": c["id"], **_run_case(c, use_llm=True)})
        if i % 20 == 0:
            print(f"  进度 {i}/{len(cases)}  用时 {int(time.time()-t0)}s")
    print()

    m_a = _metrics(rec_a, cases)
    m_b = _metrics(rec_b, cases)
    golds = {c["id"]: c["expected"] for c in cases}
    a_by = {r["id"]: r for r in rec_a}
    b_by = {r["id"]: r for r in rec_b}

    # ---- 逐条比对：LLM 引入的新错误 vs 修好的错误 ----
    llm_broke, llm_fixed = [], []
    for cid, g in golds.items():
        a_ok = a_by[cid]["decision"] == g
        b_ok = b_by[cid]["decision"] == g
        if a_ok and not b_ok:
            llm_broke.append({"id": cid, "expect": g, "degraded": a_by[cid]["decision"],
                              "real_llm": b_by[cid]["decision"],
                              "llm_calls": b_by[cid]["llm_calls"],
                              "cost": b_by[cid]["cost_yuan"],
                              "subject_candidates": b_by[cid]["subject_candidates"]})
        elif b_ok and not a_ok:
            llm_fixed.append({"id": cid, "expect": g, "degraded": a_by[cid]["decision"],
                               "real_llm": b_by[cid]["decision"],
                               "llm_calls": b_by[cid]["llm_calls"]})
    flipped = [{"id": cid, "degraded": a_by[cid]["decision"], "real_llm": b_by[cid]["decision"],
                "expect": g}
               for cid, g in golds.items()
               if a_by[cid]["decision"] != b_by[cid]["decision"]]

    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model": config.LLM_MODEL,
        "base_url": config.LLM_BASE_URL,
        "dataset": {"file": "data/eval.json", "n": len(cases)},
        "channel_A_deterministic": m_a,
        "channel_B_real_llm": m_b,
        "delta": {
            "accuracy": round(m_b["accuracy"] - m_a["accuracy"], 4),
            "f1_reject": round(m_b["f1_reject"] - m_a["f1_reject"], 4),
            "cost_yuan_per_ticket": round(m_b["cost_yuan_per_ticket"] - m_a["cost_yuan_per_ticket"], 6),
            "latency_ms_avg": m_b["latency_ms_avg"] - m_a["latency_ms_avg"],
        },
        "hallucination_analysis": {
            "note": "幻觉 = 确定性通道判对、真实 LLM 通道判错（LLM 引入的新错误）",
            "llm_broke_count": len(llm_broke),
            "llm_broke": llm_broke,
            "llm_fixed_count": len(llm_fixed),
            "llm_fixed": llm_fixed,
            "decision_flips": len(flipped),
            "flips": flipped,
        },
        "records": [{"id": c["id"], "expected": golds[c["id"]],
                     "A": a_by[c["id"]], "B": b_by[c["id"]]} for c in cases],
    }
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    print("=" * 72)
    print("通道A 确定性降级通道：", json.dumps(m_a, ensure_ascii=False))
    print("通道B 真实大模型通道：", json.dumps(m_b, ensure_ascii=False))
    print("差异：", json.dumps(report["delta"], ensure_ascii=False))
    print()
    print(f"LLM 引入的新错误（幻觉）：{len(llm_broke)} 条；LLM 修好的错误：{len(llm_fixed)} 条；"
          f"决策翻转合计 {len(flipped)} 条")
    for x in llm_broke[:8]:
        print(f"  ⚠️ {x['id']} expect={x['expect']} 降级判{x['degraded']} → 真实LLM判{x['real_llm']}"
              f"（{x['llm_calls']} 次调用 ¥{x['cost']}，科目候选 {x['subject_candidates']}）")
    for x in llm_fixed[:8]:
        print(f"  ✅ {x['id']} expect={x['expect']} 降级判{x['degraded']} → 真实LLM判{x['real_llm']}")
    print()
    print(f"报告已写入 {OUT_PATH}")


if __name__ == "__main__":
    main()
