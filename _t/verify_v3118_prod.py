# -*- coding: utf-8 -*-
"""v3.11.8 生产现场自证（只读、零落盘）。

跑在生产机 /opt/vouchertutor-v3，用**生产的代码与数据**执行，不写任何存储：
  * eval 主指标（core/eval.py M3 口径修复后的真实数字）
  * 三条科目探针：白名单内 / 多级父级策略放行 / 臆造词词典命中
    —— 验证 v3.11.8 的 verified / via_policy / R053(info) 在生产链路真的生效。
"""
import json
import os
import sys

ROOT = "/opt/vouchertutor-v3"
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from core import coa  # noqa: E402
from core import eval as E  # noqa: E402
from core import rules as R  # noqa: E402

print("=" * 72)
print("1) eval 主指标（M3 与生产同口径后的真实数字）")
print("=" * 72)
rep = E.run()
for k in ("rule_only", "llm_only", "hybrid", "prod_hybrid"):
    v = rep["baselines"][k]
    print("  %-12s acc=%.3f P=%.3f R=%.3f F1=%.3f fpr=%.3f fnr=%.3f"
          % (k, v["accuracy"], v["macro_precision"], v["macro_recall"],
             v["macro_f1"], v["fpr"], v["fnr"]))

print()
print("=" * 72)
print("2) 科目探针（生产 coa + RuleEngine 现场求值）")
print("=" * 72)
CASES = [
    ("管理费用", "白名单精确核对"),
    ("研发费用-炼丹炉改造", "多级父级策略放行（词表外臆造词，应 R053 info 提示）"),
    ("管理费用-火星费用", "臆造词典第 0 层命中（应被 R044 拦截）"),
]
for subj, note in CASES:
    d = coa.detail(subj)
    ctx = R.build_ctx({"subject": subj, "amount": 100.0,
                       "summary": "现场自证探针", "date": "2024-06-30"})
    hits = R.RuleEngine().evaluate(ctx)
    ids = [(h.get("rule_id"), h.get("severity")) for h in hits]
    print("\n  [%s] %s" % (subj, note))
    print("    known=%s verified=%s via_policy=%s source=%r nonsense=%r"
          % (d.get("known"), d.get("verified"), d.get("via_policy"),
             d.get("source"), d.get("nonsense_hit")))
    print("    subject_unknown=%s subject_unverified=%s"
          % (ctx.get("subject_unknown"), ctx.get("subject_unverified")))
    print("    hits=%s" % (ids,))
    r053 = [h for h in hits if h.get("rule_id") == "R053"]
    if r053:
        print("    R053 msg=%s" % (r053[0].get("msg") or "")[:70])

print()
print("=" * 72)
print("3) 结论")
print("=" * 72)
ok_acc = rep["baselines"]["prod_hybrid"]["accuracy"] == 0.979
d1 = coa.detail("研发费用-炼丹炉改造")
ok_r053 = bool(d1.get("via_policy"))
d2 = coa.detail("管理费用-火星费用")
ok_dict = (not d2.get("known")) and bool(d2.get("nonsense_hit"))
print("  VERDICT: eval_acc_ok=%s  R053_policy_visible=%s  nonsense_dict_ok=%s"
      % (ok_acc, ok_r053, ok_dict))
