# -*- coding: utf-8 -*-
"""全量真值评估：111 张真实票据里能唯一配对发票 PDF 的全部纳入。

## 真值从哪来（这一段最容易搞错）

111 张 = **55 张会计 A、B 本来一致**（无需定标）+ **56 张两人分歧**（已由第三方会计 C 定标）。
所以真值覆盖是完整的，不存在"只定标了一部分"。
直接取 A 的结论会漏掉 56 张真分歧票，只取 C 只覆盖 56 张——必须合并。

## 评测基准日为什么必须是 2026-12-31

真实票据开票日期是 2026-11。若沿用主集的 2024-12-31，
每一张都会命中「记账日期落在未来」（SEM-FUTURE），被压成 reject。
实测：用 2024-12-31 跑，24 条正确票全变 reject、准确率掉到 44.2%；
改成 2026-12-31 后才是真实表现。**这不是系统缺陷，是评测配置。**

## 两个口径的分工

  14 张（只含 A/B 分歧票）→ 测"系统在最难的那部分票上表现如何"，
       准确率会虚高（都是 review 类票），适合看误放行，不适合当总体准确率。
  43 张（全量真值）        → 才是对外该引用的总体口径。

用法：
    python tools/real_invoice_full_truth.py                     # 默认读仓库内脱敏样例
    python tools/real_invoice_full_truth.py --tickets <发票目录>
"""
import csv
import glob
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
# 必须落在票据开票年份之内，见上
os.environ["VT_REF_DATE"] = "2026-12-31"

from tools.invoice_pdf_run import parse_invoice   # noqa: E402
from core.eval import _prod_hybrid                # noqa: E402

D = os.path.join(ROOT, "data", "ruleout_real")
DEFAULT_TICKETS = os.path.join(D, "tickets")
OUT = os.path.join(D, "111张全量真值-系统判定.csv")


def load(name):
    with open(os.path.join(D, name), encoding="utf-8-sig") as f:
        return {r["编号"]: r for r in csv.DictReader(f) if r.get("编号")}


def main():
    tickets = DEFAULT_TICKETS
    if "--tickets" in sys.argv:
        i = sys.argv.index("--tickets")
        tickets = sys.argv[i + 1]
    if not os.path.isdir(tickets):
        raise SystemExit("找不到发票目录：%s\n"
                         "用法：python tools/real_invoice_full_truth.py --tickets <目录>\n"
                         "      默认 %s（仓库内仅附少量脱敏样例）" % (tickets, DEFAULT_TICKETS))

    A, B, C = load("标注表-A-111张.csv"), load("标注表-B-111张.csv"), \
        load("标注表-C-56条分歧定标.csv")

    # 配对方式一：文件名带编号（仓库内脱敏样例，如 RO016-牛奶-两人分歧.pdf）
    # 配对方式二：文件名带金额（原始票据，如 奶102.49.pdf）
    by_id, by_amt = {}, {}
    for f in glob.glob(os.path.join(tickets, "**", "*.pdf"), recursive=True):
        base = os.path.basename(f)
        mid = re.match(r"(RO\d+)", base)
        if mid:
            by_id.setdefault(mid.group(1), []).append(f)
            continue
        m = re.search(r"([\d]+(?:\.[\d]+)?)\.pdf$", base)
        if m:
            by_amt.setdefault(round(float(m.group(1)), 2), []).append(f)

    rows = []
    used = set()                     # 已经被别的标注用掉的发票，不能再配给第二条
    for rid in sorted(A):
        lab = A[rid]
        cands = by_id.get(rid) or by_amt.get(round(float(lab["金额"] or 0), 2), [])
        cands = [c for c in cands if c not in used]
        if len(cands) != 1:          # 同金额多张，无法唯一对应
            continue
        used.add(cands[0])
        inv = parse_invoice(cands[0])
        sub = lab["录入科目"].split("/")[0] or "管理费用"
        v = {"summary": inv["item"], "amount": inv["amount"], "subject": sub,
             "scene": lab["业务场景"] or "expense", "date": inv["date"],
             "invoice_no": inv["invoice_no"], "seller": inv.get("seller", ""),
             "lines": [{"summary": inv["item"], "debit": inv["amount"], "credit": 0, "subject": sub},
                       {"summary": "银行存款", "debit": 0, "credit": inv["amount"], "subject": "银行存款"}]}
        if rid in C:
            truth, src = C[rid]["仲裁结论（accept/flag/reject）"], "C定标"
        else:
            truth, src = lab["你的结论"], "A=B一致"
        rows.append({"编号": rid, "真值来源": src, "真值": truth,
                     "系统判定": _prod_hybrid(v), "票面品名": inv["item"]})

    with open(OUT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["编号", "真值来源", "真值", "系统判定", "票面品名"])
        w.writeheader()
        w.writerows(rows)

    def stat(sel, title):
        n = len(sel)
        acc = sum(1 for r in sel if r["真值"] == r["系统判定"])
        should = [r for r in sel if r["真值"] in ("flag", "reject")]
        miss = sum(1 for r in should if r["系统判定"] == "accept")
        ok = [r for r in sel if r["真值"] == "accept"]
        over = sum(1 for r in ok if r["系统判定"] != "accept")
        print("%s（%d 张）" % (title, n))
        print("  准确率   %d/%d = %.1f%%" % (acc, n, acc * 100 / max(n, 1)))
        print("  误放行   %d/%d = %.1f%%   ← 该拦没拦，财务上最危险的方向"
              % (miss, len(should), miss * 100 / max(len(should), 1)))
        if ok:
            print("  误拒     %d/%d = %.1f%%" % (over, len(ok), over * 100 / len(ok)))
        print()

    if not rows:
        print("当前目录没有可配对的发票：%s" % tickets)
        return

    print("=" * 70)
    print("真实发票 · 全量真值评估（基准日 %s）" % os.environ["VT_REF_DATE"])
    print("=" * 70)
    print("真值合并规则：A、B 一致的 55 张取 A 的结论；56 张分歧取会计 C 定标。")
    print("可唯一配对发票 PDF 的共 %d 张。" % len(rows))
    if len(rows) < 40:
        print("⚠️ 当前是样例目录，只验证流程可跑通；完整结果需把全部发票放进 --tickets 目录。")
    print()
    stat(rows, "全量真值（对外主口径）")
    stat([r for r in rows if r["真值来源"] == "C定标"], "仅分歧票（说明 69.2% 为何偏高）")

    bad = [r for r in rows if r["真值"] != r["系统判定"]]
    print("失配 %d 条：" % len(bad))
    for r in bad:
        print("  %-7s %-7s→%-7s %-8s %s" % (r["编号"], r["真值"], r["系统判定"],
                                            r["真值来源"], r["票面品名"][:32]))
    print()
    print("已写入 %s" % os.path.relpath(OUT, ROOT))


if __name__ == "__main__":
    main()
