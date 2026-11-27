#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""幻觉口径扩展与置信度校准（回应"幻觉定义偏窄"的质疑）

原口径只统计「判定幻觉」= 确定性通道判对、真实 LLM 通道判错。但评委可以合理追问：
LLM 在边界票上"**自信但错**"怎么算？科目说错了算不算幻觉？讲解与准则不符呢？

本脚本把幻觉拆成可统计的四类，并对能自动判定的三类给出实测数字：

  H1 判定幻觉：判定结论被大模型带偏（确定性对 → LLM 错）
  H2 科目幻觉：LLM 给出的 Top-1 科目与金标准不符（金标准集 36 条可自动判定）
  H3 自信幻觉：LLM 给出的科目置信度 ≥ 阈值，却与金标准不符（最危险的一类）
  H4 表述幻觉：讲解/理由与准则条目不符 —— 当前**无法自动判定**，如实声明，
     并给出人工抽检协议（抽 20 条、2 人独立判定、算一致率）

同时输出**置信度校准表**：把 LLM 的置信度分箱，统计每箱的实际命中率 ——
如果"高置信"箱的命中率反而低，说明模型在过度自信，这就是校准问题。

用法：python3 tools/_llm_hallucination.py
输出：data/llm_hallucination_report.json
"""
import io
import json
import os
import sys
import tempfile
import time
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                     # noqa: E402
from agents.orchestrator import MultiAgentEngine   # noqa: E402
from core import memory as memory_mod             # noqa: E402

SUBJ = os.path.join(ROOT, "data", "eval_subject.json")
PROBE = os.path.join(ROOT, "data", "eval_llm_probe.json")
OUT = os.path.join(ROOT, "data", "llm_hallucination_report.json")
CONF_HIGH = 0.70   # "自信"阈值：置信度 ≥ 0.70


def _run(case):
    """跑一条，返回 LLM 通道下的 Top-1 科目与置信度。"""
    tmp = tempfile.mkdtemp(prefix="vt_hal_")
    try:
        store = memory_mod.MemoryStore(path=os.path.join(tmp, "memory.json"))
        store.save = lambda: None
        eng = MultiAgentEngine()
        eng.memory = store
        v = {"amount": case.get("amount"), "summary": case.get("summary"),
             "subject": case.get("subject"), "scene": case.get("scene"), "lines": []}
        with redirect_stdout(io.StringIO()):
            res = eng.deliberate("HAL_" + case["id"], v, "eval-case.png", None, "tenant_eval")
        sr = res.get("subject_recommendation") or {}
        cands = sr.get("candidates") or []
        cost = res.get("cost_log") or {}
        top = cands[0] if cands else {}
        return {
            "decision": res.get("decision"),
            "llm_used": bool(sr.get("llm_used")),
            "top1": top.get("subject"),
            "confidence": float(top.get("confidence") or 0),
            "why": top.get("why") or "",
            "llm_calls": int(cost.get("llm_invoked") or 0),
        }
    finally:
        try:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


def _calibration(rows):
    bins = [(0.0, 0.3), (0.3, 0.5), (0.5, 0.7), (0.7, 0.9), (0.9, 1.01)]
    out = []
    for lo, hi in bins:
        sel = [r for r in rows if lo <= r["confidence"] < hi]
        if not sel:
            continue
        hit = sum(1 for r in sel if r["hit"])
        out.append({"range": "%.1f–%.1f" % (lo, min(hi, 1.0)), "n": len(sel),
                    "actual_accuracy": round(hit / len(sel), 4),
                    "mean_confidence": round(sum(r["confidence"] for r in sel) / len(sel), 4),
                    "calibration_gap": round(sum(r["confidence"] for r in sel) / len(sel) - hit / len(sel), 4)})
    return out


def main():
    data = json.load(open(SUBJ, encoding="utf-8"))
    probe = json.load(open(PROBE, encoding="utf-8"))
    cases = data["cases"] + probe["cases"]

    rows = []
    for c in cases:
        r = _run(c)
        gold = c.get("expected_subject")
        r.update({"id": c["id"], "gold": gold, "set": "gold36" if c in data["cases"] else "probe8",
                  "hit": bool(r["top1"]) and r["top1"] == gold})
        rows.append(r)

    n = len(rows)
    h2 = [r for r in rows if not r["hit"]]                                  # 科目幻觉
    h3 = [r for r in h2 if r["confidence"] >= CONF_HIGH]                    # 自信幻觉
    h4_protocol = {"name": "表述幻觉（H4）",
                   "定义": "讲解/理由文本与准则条目不符（例如引用了错误条款或自造依据）",
                   "为什么无法自动判定": "自然语言与准则的语义一致性需要人工或独立评估器判定，"
                                        "关键词匹配会给出虚假的高/低分",
                   "人工抽检协议": "随机抽 20 条 LLM 参与的边界票 → 2 名标注者独立判断"
                                  "「讲解是否与准则一致」→ 计算一致率；不一致条目回流修正提示词与知识库",
                   "当前状态": "尚未执行（需人力），如实声明"}

    # H1 判定幻觉沿用 A/B 报告
    ab = json.load(open(os.path.join(ROOT, "data", "llm_ab_report.json"), encoding="utf-8"))
    h1 = int((ab.get("hallucination_analysis") or {}).get("llm_broke_count") or 0)

    # 过度自信统计：置信度 ≥0.7 但不命中的比例
    overconf = [r for r in rows if r["confidence"] >= CONF_HIGH]
    overconf_miss = [r for r in overconf if not r["hit"]]

    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model": config.LLM_MODEL,
        "datasets": {"gold_subject": len(data["cases"]), "probe_edges": len(probe["cases"]), "total": n},
        "H1_decision_hallucination": {
            "definition": "确定性通道判对、真实 LLM 通道判错（判定结论被带偏）",
            "count": h1, "of": 240, "rate": round(h1 / 240.0, 4)},
        "H2_subject_hallucination": {
            "definition": "LLM 给出的 Top-1 科目与金标准不符（金标准集 + 盲区探针）",
            "count": len(h2), "of": n, "rate": round(len(h2) / n, 4),
            "cases": [{"id": r["id"], "gold": r["gold"], "llm": r["top1"],
                       "confidence": r["confidence"]} for r in h2]},
        "H3_confident_hallucination": {
            "definition": "LLM 置信度 ≥ %.2f 却与金标准不符（最危险的一类）" % CONF_HIGH,
            "count": len(h3), "of": len(overconf),
            "rate_within_confident": round(len(h3) / max(1, len(overconf)), 4),
            "cases": [{"id": r["id"], "gold": r["gold"], "llm": r["top1"],
                       "confidence": r["confidence"], "why": r["why"][:60]} for r in h3]},
        "H4_narrative_hallucination": h4_protocol,
        "calibration": _calibration(rows),
        "overconfidence": {
            "confident_tickets": len(overconf),
            "confident_but_wrong": len(overconf_miss),
            "note": "若「高置信且错误」占比高，说明模型在该场景过度自信；"
                    "本系统的对策不是相信置信度，而是用叶子科目保护 + Top-1 主位保护"
                    "把它的写权限降为「建议」。"},
        "records": rows,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    print("=" * 72)
    print("幻觉口径扩展统计（模型：%s）" % config.LLM_MODEL)
    print("=" * 72)
    print(f"样本：{n} 条（金标准科目 {len(data['cases'])} + 盲区探针 {len(probe['cases'])}）")
    print(f"  H1 判定幻觉      {h1}/240            （判定结论被带偏）")
    print(f"  H2 科目幻觉      {len(h2)}/{n}          Top-1 科目与金标准不符")
    print(f"  H3 自信幻觉      {len(h3)}/{len(overconf)}      置信度≥{CONF_HIGH:.2f} 却不对（最危险）")
    print(f"  H4 表述幻觉      未自动统计 —— 如实声明，给出人工抽检协议")
    print()
    print("置信度校准（分箱）：")
    for b in report["calibration"]:
        print(f"  置信 {b['range']}  n={b['n']:<3} 实际命中 {b['actual_accuracy']:.1%}"
              f"  平均置信 {b['mean_confidence']:.2f}  校准差 {b['calibration_gap']:+.2f}")
    if h3:
        print("\n自信但错的样例：")
        for r in h3[:8]:
            print(f"  {r['id']} 金标准「{r['gold']}」LLM「{r['top1']}」置信 {r['confidence']:.2f}")
    print(f"\n报告已写入 {OUT}")


if __name__ == "__main__":
    main()
