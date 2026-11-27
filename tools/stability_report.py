# -*- coding: utf-8 -*-
"""标注一致性稳定性分析（stability_report.py）。

回答一个评委很可能追问、而且我们**自己先发现**的问题：
    "你们说机器第二标注 Kappa = 0.49，这个数字稳不稳？"

真实情况：**不稳。** 同一口径、同一模型连续跑，Kappa 会在一个区间里波动。
这不是 bug，是 LLM 采样的固有随机性（temperature 0.2 仍然有波动）。

为什么必须把它算出来、写进材料：
  1. **诚实**：如果只报最好的一次，那是选择性报告 —— 评委复跑一次对不上就全盘崩塌。
  2. **它本身就是论据**：机器第二标注的 Kappa 都这么不稳，
     说明"单人标注"是真风险，也说明**人工标注必须做、且必须给出多次测量**。
  3. **给区间而不是单点**，这才是能站住的口径。

用法：
  python3 tools/stability_report.py            # 汇总 data/annotation_history/ 下全部运行
  python3 tools/stability_report.py --json
产出：
  data/stability_report.json
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config  # noqa: E402

HIST_DIR = os.path.join(config.DATA_DIR, "annotation_history")
OUT = os.path.join(config.DATA_DIR, "stability_report.json")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(HIST_DIR, "kappa_run_*.json")))
    if not files:
        print("[x] 没有找到历史运行记录（%s）" % HIST_DIR)
        print("    先跑：python3 tools/independent_annotator.py --history")
        return 1

    runs = []
    for f in files:
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
        except Exception:
            continue
        da = d.get("direction_analysis") or {}
        runs.append({
            "file": os.path.basename(f),
            "generated_at": d.get("generated_at"),
            "kappa": d.get("kappa"),
            "po": d.get("po"),
            "agree": d.get("agree"),
            "n": d.get("n"),
            "level": d.get("level"),
            "B_stricter": da.get("B_stricter_than_A"),
            "B_looser": da.get("B_looser_than_A"),
            "hard_split": da.get("hard_split_count"),
        })

    ks = [r["kappa"] for r in runs if r.get("kappa") is not None]
    pos = [r["po"] for r in runs if r.get("po") is not None]
    hs = [r["hard_split"] for r in runs if r.get("hard_split") is not None]

    def _stat(v):
        if not v:
            return None
        return {
            "n": len(v),
            "mean": round(statistics.mean(v), 4),
            "median": round(statistics.median(v), 4),
            "min": round(min(v), 4),
            "max": round(max(v), 4),
            "stdev": (round(statistics.stdev(v), 4) if len(v) > 1 else 0.0),
            "range": round(max(v) - min(v), 4),
        }

    out = {
        "generated_at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
        "purpose": "量化『机器第二标注的 Kappa 本身不稳定』这一事实，给区间而不是单点",
        "runs": runs,
        "kappa_stats": _stat(ks),
        "po_stats": _stat(pos),
        "hard_split_stats": _stat(hs),
        "conclusion": (
            "同一口径连续 %d 次运行，Kappa 在 %.3f ~ %.3f 之间波动（极差 %.3f，标准差 %.3f）。"
            % (len(ks), min(ks), max(ks), max(ks) - min(ks),
               statistics.stdev(ks) if len(ks) > 1 else 0.0)
            if ks else "样本不足"),
        "why_it_matters": [
            "① 诚实性：如果只报最好的一次，那是选择性报告 —— 评委复跑一次对不上，前面的可信度会一起崩。",
            "② 它本身就是论据：机器第二标注都这么不稳，说明『单人标注』是真风险，"
            "人工双人复核必须做，而且必须给多次测量。",
            "③ 给区间而不是单点，才是能站住的口径：我们对外报的是区间。",
        ],
        "hard_split_note": (
            "「硬性分歧」= 一方判 reject、另一方判 accept 的样本（对硬性违规认定不同）。"
            "它们不是标注噪声，而是**限额口径的定义问题**（例如大额采购付款是否触发刚性上限），"
            "需要人工裁定口径，而不是掩盖成一致。"),
        "disclaimer": (
            "以上全部来自**机器**第二标注者，不是人工。它证明的是工具链可跑通 + "
            "风险被量化 + 口径分歧被定位，**不可**当作人工一致性对外宣称。"),
    }

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0

    print("=" * 70)
    print("标注一致性稳定性分析 —— 同一口径重复运行")
    print("=" * 70)
    for r in runs:
        print("  %s  kappa=%.4f  Po=%.4f  更严=%s 更松=%s 硬分歧=%s"
              % (r["generated_at"], r.get("kappa") or 0, r.get("po") or 0,
                 r.get("B_stricter"), r.get("B_looser"), r.get("hard_split")))
    print("-" * 70)
    s = out["kappa_stats"] or {}
    print("Kappa: 均值 %.4f · 中位 %.4f · 区间 [%.4f, %.4f] · 极差 %.4f · 标准差 %.4f"
          % (s.get("mean", 0), s.get("median", 0), s.get("min", 0),
             s.get("max", 0), s.get("range", 0), s.get("stdev", 0)))
    p = out["po_stats"] or {}
    print("一致率: 均值 %.1f%% · 区间 [%.1f%%, %.1f%%]"
          % ((p.get("mean") or 0) * 100, (p.get("min") or 0) * 100,
             (p.get("max") or 0) * 100))
    h = out["hard_split_stats"] or {}
    print("硬性分歧: 均值 %.1f 条 · 区间 [%s, %s]"
          % (h.get("mean") or 0, h.get("min"), h.get("max")))
    print("-" * 70)
    print("结论：%s" % out["conclusion"])
    print()
    for w in out["why_it_matters"]:
        print("  %s" % w)
    print()
    print("  %s" % out["hard_split_note"])
    print("  %s" % out["disclaimer"])
    print()
    print("已写入：%s" % OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
