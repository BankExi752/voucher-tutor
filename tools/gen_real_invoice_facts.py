# -*- coding: utf-8 -*-
"""把真实发票口径写成「区间 + 出处」，并且由脚本生成，不手抄。

## 为什么要有这个脚本

同一套代码跑两个发票目录会得到两个数（完整票面 50.0%，脱敏样例 47.6%），
差异只来自 RO040 一张票。手抄数字的后果是：材料里只写好看的那个，
评委换个目录一跑就对不上——这正是上一轮被抓到的问题。

所以：所有对外材料里的真实发票数字，**只能从本脚本生成**。
数字变了，重跑本脚本、再把生成结果贴进材料；不要手工改。

用法：
    python tools/gen_real_invoice_facts.py              # 打印 + 写 data/ruleout_real/facts.json
    python tools/gen_real_invoice_facts.py --full <原始票据目录>
"""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VT_REF_DATE", "2026-12-31")

DB = os.path.join(ROOT, "data", "ruleout_real", "dual_truth.json")
OUT = os.path.join(ROOT, "data", "ruleout_real", "facts.json")


def pct(x):
    return "%.1f%%" % (x * 100)


def main():
    if not os.path.exists(DB):
        raise SystemExit("缺少 %s\n先跑：\n  python tools/real_invoice_full_truth.py "
                         "--tickets-a <原始票据目录> --tickets-b data/ruleout_real/tickets "
                         "--json data/ruleout_real/dual_truth.json" % DB)
    with open(DB, encoding="utf-8") as f:
        d = json.load(f)
    a, b = d["a"]["all"], d["b"]["all"]
    ga, gb = d["a"]["gap_only"], d["b"]["gap_only"]

    acc_lo, acc_hi = sorted([a["accuracy"], b["accuracy"]])
    fp_lo, fp_hi = sorted([a["false_pass_rate"], b["false_pass_rate"]])
    gap_lo, gap_hi = sorted([ga["accuracy"], gb["accuracy"]])

    facts = {
        "n": a["n"],
        "accuracy_range": [acc_lo, acc_hi],
        "accuracy_full_face": a["accuracy"],
        "accuracy_desensitized": b["accuracy"],
        "false_pass_range": [fp_lo, fp_hi],
        "false_pass_full_face": a["false_pass"],
        "false_pass_desensitized": b["false_pass"],
        "should_block": a["should_block"],
        "gap_only_n": ga["n"],
        "gap_only_accuracy_range": [gap_lo, gap_hi],
        "diff": d["diff"],
        "ref_date": d["a"]["ref_date"],
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(facts, f, ensure_ascii=False, indent=1)

    # 统一表述：材料里直接贴这一段
    print("真实发票口径（%d 张，基准日 %s）" % (facts["n"], facts["ref_date"]))
    print("  准确率     %s–%s（完整票面 %s / 脱敏样例 %s）"
          % (pct(acc_lo), pct(acc_hi), pct(a["accuracy"]), pct(b["accuracy"])))
    print("  误放行     %s–%s（%d/%d）← 财务上最危险的方向"
          % (pct(fp_lo), pct(fp_hi), a["false_pass"], a["should_block"]))
    print("  仅分歧票   %d 张，准确率 %s–%s" % (ga["n"], pct(gap_lo), pct(gap_hi)))
    for rid, pa, pb, truth, sa, sb in facts["diff"]:
        print("  差异 %s：完整票面=%s / 脱敏=%s（真值 %s）——脱敏擦掉了开票方" % (rid, pa, pb, truth))
    print("\n已写 %s" % os.path.relpath(OUT, ROOT))
    print("\n一句话版（建议直接用于答辩开场）：")
    print("  42 张真实发票，准确率 %s–%s，误放行只有 %s–%s。"
          % (pct(acc_lo), pct(acc_hi), pct(fp_lo), pct(fp_hi)))


if __name__ == "__main__":
    main()
