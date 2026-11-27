# -*- coding: utf-8 -*-
"""240 题评测集回归跑批（可用于任意代码根目录）。

用法:
    python3 regress.py <ROOT> <OUT_JSON>

输出: 每条样例的 expected / 生产口径判定 / SEM 层命中详情，以及汇总指标。
"""
import io
import json
import os
import sys
import traceback
from contextlib import redirect_stdout

ROOT = sys.argv[1] if len(sys.argv) > 1 else "/opt/vouchertutor-v3"
OUT = sys.argv[2] if len(sys.argv) > 2 else "/tmp/regress.json"

# 【v3.10.7】评测基准日必须对齐账套业务期末（2024-12-31）。
# 不设的话 core/semantic.py::_ref_date() 取"今天"，评测集里 2025-02-15 / 2026-05-20
# 两条样例相对今天都是**过去日期**，SEM-FUTURE 天然不命中 —— 白掉 2 分，
# 而这两分与系统好坏无关，纯粹是评测口径没对齐。
# 用 setdefault：外部显式指定 VT_REF_DATE 时以外部为准（保留回放能力）。
os.environ.setdefault("VT_REF_DATE", "2024-12-31")

sys.path.insert(0, ROOT)

import config  # noqa: E402
assert os.path.abspath(config.DATA_DIR).startswith(os.path.abspath(ROOT)), \
    "DATA_DIR 未指向目标根目录: %s" % config.DATA_DIR

from core import eval as eval_mod        # noqa: E402
from core import rules as rules_mod      # noqa: E402
from core import semantic as sem_mod     # noqa: E402
from core import nexent as nexent_mod    # noqa: E402


def hits_of(v):
    """复刻 _hybrid 的命中装配，但把命中列表抛出来。"""
    ctx = eval_mod._ctx(v)
    hits = rules_mod.RuleEngine().evaluate(ctx)
    derived = sem_mod.semantic_hits(v, ctx)
    return ctx, hits + derived


cases = json.load(open(os.path.join(ROOT, "data", "eval.json"), encoding="utf-8"))
rows = []
for c in cases:
    v = c.get("input") or {}
    rec = {"id": c["id"], "expected": c.get("expected"), "tier": c.get("tier")}
    try:
        with redirect_stdout(io.StringIO()):
            rec["prod"] = eval_mod._prod_hybrid(dict(v))
            _ctx, _hits = hits_of(dict(v))
        rec["sem_partial"] = [h.get("rule_id") for h in _hits
                              if h.get("rule_id", "").startswith("SEM-PARTIAL")]
        rec["sem_all"] = [h.get("rule_id") for h in _hits
                          if h.get("rule_id", "").startswith("SEM")]
        rec["hit_ids"] = [h.get("rule_id") for h in _hits]
        rec["hits"] = [{"id": h.get("rule_id"), "sev": h.get("severity"),
                        "w": h.get("weight"), "msg": h.get("msg"),
                        "exempt": h.get("exempt_rows"),
                        "suspect": h.get("suspect_rows")} for h in _hits]
    except Exception:
        rec["error"] = traceback.format_exc()[-400:]
        rec["prod"] = "ERR"
    rows.append(rec)

gold = [r["expected"] for r in rows]
pred = [r["prod"] for r in rows]
ok = sum(1 for a, b in zip(gold, pred) if a == b)
res = {"root": ROOT, "n": len(rows), "correct": ok,
       "accuracy": round(ok / max(1, len(rows)), 4),
       "wrong": [{"id": r["id"], "expected": r["expected"], "got": r["prod"],
                  "sem": r.get("sem_partial"), "err": r.get("error")}
                 for r in rows if r["prod"] != r["expected"]],
       "rows": rows}
json.dump(res, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("ROOT=", ROOT)
print("accuracy= %d/%d = %.4f" % (ok, len(rows), ok / max(1, len(rows))))
for w in res["wrong"]:
    print("  MISMATCH", w)
errs = [r["id"] for r in rows if r.get("error")]
print("errors:", errs)
