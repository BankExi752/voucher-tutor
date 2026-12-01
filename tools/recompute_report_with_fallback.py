# -*- coding: utf-8 -*-
"""重算权威口径：用**当前引擎**对 240 题实跑，再叠加 P3 未知场景兜底。

## 为什么改成全量实跑（v3.8.0）

旧做法是增量式的：拿 eval_report.json 的 predicted 序列，只把少数几条
「accept → flag」。它的前提是"引擎没变，只有兜底层变了"。但 v3.8.0 动了
SEM-PERSONAL-CAT 和 SEM-NONBUSINESS，引擎本身变了，增量法会漏掉引擎侧的变化。

现在改成：对 data/eval.json 的 240 条**逐条调用当前 _prod_hybrid + 兜底层**，
用自己的输出当 predicted，再用 core.eval._metrics 算指标。

## 不做什么

· 不重跑 LLM：判定内核 0 token，_prod_hybrid 是确定性函数；LLM 只负责讲解与候选，
  不影响 accept/flag/reject。所以成本、耗时、token 这些字段沿用原报告的实测值。
· 不手写数字：accuracy / F1 / FPR / FNR 全部由 _metrics 算出。
· 不改原始 eval_report.json，另存 eval_report_fallback.json 供对照。

## 评测基准日

必须对齐账套业务期末 2024-12-31（同 _t/regress.py）。否则 2025-02-15、
2026-05-20 两条日期样例相对"今天"都是过去日期，SEM-FUTURE 不命中，
白丢 2 分，且丢的与系统好坏无关。

用法：python tools/recompute_report_with_fallback.py
"""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VT_REF_DATE", "2024-12-31")

from core.eval import _prod_hybrid, _metrics   # noqa: E402
from core.eval import _nexent, _ctx, _eval_semantic_hits, _eval_memory_hits  # noqa: E402
from core import rules as _rules               # noqa: E402
import config                                  # noqa: E402


TRAP = []          # [(decision_before, decision_after)]，按调用顺序追加


def _prod_hybrid_traced(v):
    """跑生产口径，同时用 trap 记下兜底那一步的真实入参/出参。

    不再自己复刻整条判定链：复刻过一次，漏了安全扫描层（E201–E220 全错判），
    第二次漏了记忆层票数，reject 那一档又错。复刻等于把生产逻辑抄一遍，
    抄错一次指标就错一次。这里直接在兜底函数的调用点上观察，
    观测到的就是生产真正执行的路径，不可能失真。
    """
    import core.eval as _E
    import core.unknown_scene_fallback as _fb
    orig = _fb.apply

    def spy(decision, voucher, hits):
        out = orig(decision, voucher, hits)
        TRAP.append((decision, out))
        return out

    _fb.apply = spy
    _E._fallback.apply = spy
    try:
        return _prod_hybrid(dict(v))
    finally:
        _fb.apply = orig
        _E._fallback.apply = orig


def load_items():
    with open(os.path.join(ROOT, "data", "eval.json"), encoding="utf-8") as f:
        data = json.load(f)
    items = data if isinstance(data, list) else (data.get("items") or data.get("cases") or [])
    out = []
    for x in items:
        v = dict(x.get("input") or x)
        v.setdefault("id", x.get("id"))
        out.append((x.get("id"), x.get("expected"), v))
    return out


def main():
    with open(os.path.join(ROOT, "data", "eval_report.json"), encoding="utf-8") as f:
        ev = json.load(f)

    items = load_items()
    print("评测基准日 VT_REF_DATE =", os.environ["VT_REF_DATE"])
    print("样本 %d 条" % len(items))

    golds, bare_preds, new_preds, changed = [], [], [], []
    for rid, gold, v in items:
        # _prod_hybrid 内部已含 P3 兜底（core/eval.py 调 core.unknown_scene_fallback）
        TRAP.clear()
        p = _prod_hybrid_traced(v)
        # 兜底只改 accept→flag：若这道门真的把结论翻了过去，就算兜底生效
        p0 = "accept" if any(a == "accept" and b != "accept" for a, b in TRAP) else p
        golds.append(gold)
        bare_preds.append(p0)
        new_preds.append(p)
        if p != p0:
            changed.append((rid, p0, p))

    m_engine = _metrics(bare_preds, golds)
    m_new = _metrics(new_preds, golds)

    print()
    print("被兜底改判（accept → flag）：")
    for rid, a, b in changed:
        print("  %s  %s → %s" % (rid, a, b))
    if not changed:
        print("  （无）")

    mis = [(rid, g, p) for (rid, g, _), p in zip(items, new_preds) if g != p]
    print()
    print("最终失配 %d 条：%s" % (len(mis), ", ".join("%s(%s→%s)" % x for x in mis)))

    print()
    print("权威口径：")
    print("  %-9s %6s   %6s" % ("", "不含兜底", "生产口径"))
    for k in ("accuracy", "macro_f1", "fpr", "fnr"):
        print("  %-9s %.4f    %.4f" % (k, m_engine.get(k, 0), m_new.get(k, 0)))

    # 写报告：保留原结构（LLM 成本等实测字段），只换 records 的 predicted 与 overall
    by_id = {r.get("id"): r for r in (ev.get("records") or [])}
    new_records = []
    for (rid, _gold, _v), p in zip(items, new_preds):
        r2 = dict(by_id.get(rid) or {"id": rid})
        r2["predicted"] = p
        new_records.append(r2)
    out = dict(ev)
    out["records"] = new_records
    out["overall"] = m_new
    # failures 必须跟着重算，否则报告里会出现"overall 说 238/240、failures 列 6 条"
    # 这种自相矛盾（旧版就是这么错的）。
    out["failures"] = [
        {"id": rid, "expected": g, "predicted": p}
        for (rid, g, _v), p in zip(items, new_preds) if g != p
    ]
    out["engines"] = {
        "rule_only_and_hybrid": "core/eval._prod_hybrid @ v3.8.0",
        "ref_date": os.environ["VT_REF_DATE"],
    }
    out["with_unknown_fallback"] = {
        "applied": True,
        "changed": [{"id": rid, "from": a, "to": b} for rid, a, b in changed],
        "note": "当前引擎全量实跑后叠加 P3 未知场景兜底；未重跑 LLM（判定内核 0 token）",
    }
    p = os.path.join(ROOT, "data", "eval_report_fallback.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print()
    print("已写入", os.path.relpath(p, ROOT))


if __name__ == "__main__":
    main()
