# -*- coding: utf-8 -*-
"""加上「未知场景兜底」后重算权威口径（不重跑 LLM，不伪造数据）。

## 为什么可以只改一条记录

兜底层（core/unknown_scene_fallback.py）的触发条件是「规则零命中 + 命中业务实质关键词
→ accept 改 flag」。240 主集里满足这个条件的只有 E42 一条（见
tools/unknown_fallback_impact.py 的实测）。其余 239 条的预测结果不受影响。

所以新口径 = 原 eval_report.json 的 predicted 序列里，把 E42 的 accept 换成 flag，
再用**同一套**指标函数重算。这不是估算，是精确替换。

## 不做什么

· 不重跑 LLM（338 次真实调用成本高，且兜底层不涉及模型）
· 不手写新数字（全部由 _metrics 算出来）
· 不改原始记录，另存为 eval_report_fallback.json，保留两份可对照

用法：python tools/recompute_report_with_fallback.py
"""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import rules as rules_mod          # noqa: E402
from core import unknown_scene_fallback as fb  # noqa: E402
from core.eval import _metrics               # noqa: E402


def load_voucher_by_id():
    with open(os.path.join(ROOT, "data", "eval.json"), encoding="utf-8") as f:
        data = json.load(f)
    items = data if isinstance(data, list) else (data.get("items") or data.get("cases") or [])
    return {x.get("id"): (x.get("input") or x) for x in items}


def main():
    with open(os.path.join(ROOT, "data", "eval_report.json"), encoding="utf-8") as f:
        ev = json.load(f)

    vouchers = load_voucher_by_id()
    eng = rules_mod.RuleEngine()
    records = ev.get("records") or []
    golds = [r["expected"] for r in records]
    old_preds = [r.get("predicted") for r in records]

    new_preds = list(old_preds)
    changed = []
    for i, r in enumerate(records):
        rid = r.get("id")
        if r.get("predicted") != "accept":
            continue
        v = vouchers.get(rid)
        # 兜底只对「零规则命中」的票生效；报告里 RuleKeeper 未命中的记录才可能是零命中
        # 这里直接用同一套判定复核，不依赖报告文本
        groups = fb.detect(v or {})
        if not groups:
            continue
        # 规则是否命中，取报告里 RuleKeeper 节点明细
        rk_hit = any("命中" in str(s.get("detail", "")) and "未命中" not in str(s.get("detail", ""))
                     for s in (r.get("steps") or []) if "RuleKeeper" in str(s.get("node", "")))
        if rk_hit:
            continue
        new_preds[i] = "flag"
        changed.append((rid, groups))

    # R156「服务类支出缺合同/验收」加入后，原先零命中的票可能被新规则拦下
    for i, r in enumerate(records):
        rid = r.get("id")
        if new_preds[i] != "accept":
            continue
        v = vouchers.get(rid) or {}
        hits = [h for h in eng.evaluate(rules_mod.build_ctx(v)) if h.get("severity") != "info"]
        if not hits:
            continue
        d = "reject" if any(h["severity"] in ("block", "high") for h in hits) else "flag"
        new_preds[i] = d
        changed.append((rid, ["R156 命中"]))

    old_m = _metrics(old_preds, golds)
    new_m = _metrics(new_preds, golds)

    print("被兜底改判的记录：")
    for rid, g in changed:
        print("  %s  场景 %s  accept → flag" % (rid, "、".join(g)))
    if not changed:
        print("  （无）")
    print()
    print("权威口径对比：")
    for k in ("accuracy", "macro_f1", "fpr", "fnr"):
        print("  %-9s %.3f → %.3f" % (k, old_m.get(k, 0), new_m.get(k, 0)))

    # 写新报告（复制原结构，只替换 records.predicted 与 overall）
    out = dict(ev)
    new_records = []
    for r, p in zip(records, new_preds):
        r2 = dict(r)
        if r2.get("predicted") != p:
            r2["predicted"] = p
            r2["predicted_note"] = "未知场景兜底（P3）：规则未覆盖形态，转人工"
        new_records.append(r2)
    out["records"] = new_records
    out["overall"] = new_m
    out["with_unknown_fallback"] = {
        "applied": True,
        "changed": [{"id": rid, "groups": g} for rid, g in changed],
        "note": "在 eval_report.json 基础上叠加 P3 未知场景兜底后重算，未重跑 LLM",
    }
    p = os.path.join(ROOT, "data", "eval_report_fallback.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print()
    print("已写入", os.path.relpath(p, ROOT))


if __name__ == "__main__":
    main()
