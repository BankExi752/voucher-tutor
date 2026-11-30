# -*- coding: utf-8 -*-
"""把规则外盲测样本跑一遍，记录系统判定（不比较标签，只记录行为）。

用途：这批样本没有金标准标签，跑系统的目的不是算准确率，
而是看**系统在没设计过的业务形态上会怎么判**——是盲目 accept，
还是能识别出"要素不全 / 科目可疑 / 金额异常"并转人工。

输出：docs/规则外盲测-系统判定.csv
"""
import csv
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VT_REF_DATE", "2024-12-31")
sys.stdout.reconfigure(encoding="utf-8")

from core.rules import RuleEngine, build_ctx  # noqa: E402

SRC = os.path.join(ROOT, "docs", "规则外盲测样本-60条.csv")
OUT = os.path.join(ROOT, "docs", "规则外盲测-系统判定.csv")


def main():
    rows = list(csv.DictReader(open(SRC, encoding="utf-8-sig")))
    eng = RuleEngine()
    from collections import Counter
    dist = Counter()
    out = []
    for r in rows:
        amt = float(r["金额"]) if r["金额"] else 0.0
        subj = "" if r["录入科目"].startswith("（") else r["录入科目"]
        summ = "" if r["凭证摘要"].startswith("（") else r["凭证摘要"]
        # 直接用 CSV 里的原始分录（含故意做的不平/负数），不能自己重构平衡分录
        lines = []
        for seg in (r["借贷分录"] or "").split(";"):
            seg = seg.strip()
            if not seg:
                continue
            m = re.match(r"^(.*?)\s*借(-?[\d.]+)\s*贷(-?[\d.]+)$", seg)
            if m:
                lines.append({"summary": m.group(1).strip(),
                              "debit": float(m.group(2)), "credit": float(m.group(3)),
                              "subject": subj})
        v = {"amount": amt, "subject": subj, "scene": r["业务场景"], "summary": summ, "lines": lines}
        hits = [h for h in eng.evaluate(build_ctx(v)) if h.get("severity") != "info"]
        sev = {h.get("severity") for h in hits}
        if any(s in ("block", "high") for s in sev):
            dec = "reject"
        elif hits:
            dec = "flag"
        else:
            dec = "accept"
        dist[dec] += 1
        out.append({"编号": r["编号"], "场景组": r["场景组"], "摘要": r["凭证摘要"],
                    "金额": r["金额"], "科目": r["录入科目"],
                    "系统判定": dec, "命中规则": ",".join(h["rule_id"] for h in hits) or "无"})
    with open(OUT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
        w.writeheader()
        w.writerows(out)
    n = len(out)
    print("规则外样本 %d 条，系统判定分布：" % n)
    for k in ("accept", "flag", "reject"):
        print("  %-7s %2d 条 (%.0f%%)" % (k, dist[k], 100.0 * dist[k] / n))
    print("\n零命中（系统未发现任何问题）的条目：")
    for o in out:
        if o["命中规则"] == "无":
            print("  %s %-26s %s" % (o["编号"], o["场景组"], o["摘要"][:24]))
    print("\n已写入", os.path.relpath(OUT, ROOT))


if __name__ == "__main__":
    main()
