# -*- coding: utf-8 -*-
"""全量真值评估：111 张真实票据里能唯一配对发票 PDF 的全部纳入。

## 为什么有两个口径（这是最容易出错的地方）

同一套代码、同一份标注，跑两个**发票目录**会得到两个数：

  仓库自带样例 tickets/（脱敏版）  → 42 张 47.6%，误放行 2 条（5.1%）
  原始票据目录（完整票面）        → 42 张 50.0%，误放行 1 条（2.6%）

差的那一张是 RO040 图书票：脱敏时擦掉了开票方「深圳市小彼恩母婴有限公司」，
而童书判定正是靠开票方与书名判断的，线索一没，系统只能放行。

**这不是版本差异，也不是随机波动**——两个目录的差异只有这一张票，
其余 41 张判定逐条相同（见 `--tickets-a/--tickets-b` 的逐条对照）。

所以对外报数用**区间**：准确率 47.6–50.0%、误放行 2.6–5.1%。
报单值等于在两套数据里挑好看的那个。

## 真值从哪来

111 张 = 55 张会计 A、B 本来一致（取 A）+ 56 张两人分歧（取会计 C 定标）。
直接取 A 会漏掉真分歧票，只取 C 只覆盖 56 张——必须合并。

## 评测基准日

必须是 2026-12-31（票据开票年份）。若沿用主集的 2024-12-31，
每张 2026 年的票都会命中「记账日期落在未来」被压成 reject，准确率假掉到 44%。
基准日可由 `--ref-date` 覆盖，并会打印在输出里。

## 用法

    python tools/real_invoice_full_truth.py                       # 只跑仓库样例
    python tools/real_invoice_full_truth.py --tickets <目录>
    python tools/real_invoice_full_truth.py --tickets-a <完整目录> --tickets-b <脱敏目录>
    ... 加 --json out.json 输出机器可读结果（文档数字由此生成）
"""
import csv
import glob
import json
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

REF_DATE = "2026-12-31"
if "--ref-date" in sys.argv:
    REF_DATE = sys.argv[sys.argv.index("--ref-date") + 1]
os.environ["VT_REF_DATE"] = REF_DATE

from tools.invoice_pdf_run import parse_invoice   # noqa: E402
from core.eval import _prod_hybrid                # noqa: E402

D = os.path.join(ROOT, "data", "ruleout_real")
DEFAULT_TICKETS = os.path.join(D, "tickets")
OUT_CSV = os.path.join(D, "111张全量真值-系统判定.csv")


def load(name):
    with open(os.path.join(D, name), encoding="utf-8-sig") as f:
        return {r["编号"]: r for r in csv.DictReader(f) if r.get("编号")}


def pairable(tickets):
    """(编号, 发票路径)。一张发票只归一条标注——89 元那张票曾被两条标注共享。"""
    A = load("标注表-A-111张.csv")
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
    out, used = [], set()
    for rid in sorted(A):
        cands = by_id.get(rid) or by_amt.get(round(float(A[rid]["金额"] or 0), 2), [])
        cands = [c for c in cands if c not in used]
        if len(cands) != 1:
            continue
        used.add(cands[0])
        out.append((rid, cands[0]))
    return out


def evaluate(tickets):
    A, C = load("标注表-A-111张.csv"), load("标注表-C-56条分歧定标.csv")
    rows = []
    for rid, path in pairable(tickets):
        lab = A[rid]
        inv = parse_invoice(path)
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
                     "系统判定": _prod_hybrid(v), "票面品名": inv["item"],
                     "开票方": inv.get("seller", "")})

    def stat(sel):
        n = len(sel)
        if not n:
            return {"n": 0}
        acc = sum(1 for r in sel if r["真值"] == r["系统判定"])
        should = [r for r in sel if r["真值"] in ("flag", "reject")]
        miss = sum(1 for r in should if r["系统判定"] == "accept")
        ok = [r for r in sel if r["真值"] == "accept"]
        over = sum(1 for r in ok if r["系统判定"] != "accept")
        return {"n": n, "correct": acc, "accuracy": round(acc / n, 4),
                "should_block": len(should), "false_pass": miss,
                "false_pass_rate": round(miss / len(should), 4) if should else 0.0,
                "accept_n": len(ok), "false_block": over,
                "false_block_rate": round(over / len(ok), 4) if ok else 0.0}

    return {"tickets": tickets, "ref_date": REF_DATE, "rows": rows,
            "all": stat(rows), "gap_only": stat([r for r in rows if r["真值来源"] == "C定标"])}


def show(res, title):
    a, g = res["all"], res["gap_only"]
    print("%s（%d 张，基准日 %s）" % (title, a["n"], res["ref_date"]))
    print("  准确率   %d/%d = %.1f%%" % (a["correct"], a["n"], a["accuracy"] * 100))
    print("  误放行   %d/%d = %.1f%%   ← 该拦没拦，财务上最危险的方向"
          % (a["false_pass"], a["should_block"], a["false_pass_rate"] * 100))
    if a["accept_n"]:
        print("  误拒     %d/%d = %.1f%%" % (a["false_block"], a["accept_n"], a["false_block_rate"] * 100))
    if g["n"]:
        print("  仅分歧票 %d 张：准确率 %.1f%%，误放行 %.1f%%"
              % (g["n"], g["accuracy"] * 100, g["false_pass_rate"] * 100))
    print()


def arg(flag):
    return sys.argv[sys.argv.index(flag) + 1] if flag in sys.argv else None


def main():
    ta, tb = arg("--tickets-a"), arg("--tickets-b")
    single = arg("--tickets")
    if ta or tb:
        if not (ta and tb):
            raise SystemExit("--tickets-a 与 --tickets-b 要一起给")
        ra, rb = evaluate(ta), evaluate(tb)
        print("=" * 74)
        print("两套发票目录对照（同一套代码与标注，只换票面）")
        print("=" * 74)
        show(ra, "A · 完整票面")
        show(rb, "B · 脱敏样例")
        a_map = {r["编号"]: r for r in ra["rows"]}
        diff = [(r["编号"], a_map[r["编号"]]["系统判定"], r["系统判定"], r["真值"],
                 a_map[r["编号"]].get("开票方", ""), r.get("开票方", ""))
                for r in rb["rows"] if r["编号"] in a_map
                and a_map[r["编号"]]["系统判定"] != r["系统判定"]]
        print("逐条差异 %d 条：" % len(diff))
        for rid, pa, pb, truth, sa, sb in diff:
            print("  %-6s A=%-6s B=%-6s 真值=%-6s 开票方 A=%r B=%r"
                  % (rid, pa, pb, truth, sa, sb))
        payload = {"a": {k: v for k, v in ra.items() if k != "rows"},
                   "b": {k: v for k, v in rb.items() if k != "rows"},
                   "diff": diff}
    else:
        res = evaluate(single or DEFAULT_TICKETS)
        show(res, "全量真值" if single else "全量真值（仓库样例）")
        bad = [r for r in res["rows"] if r["真值"] != r["系统判定"]]
        print("失配 %d 条：" % len(bad))
        for r in bad:
            print("  %-7s %-7s→%-7s %-8s %s" % (r["编号"], r["真值"], r["系统判定"],
                                                r["真值来源"], r["票面品名"][:32]))
        with open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["编号", "真值来源", "真值", "系统判定", "票面品名", "开票方"])
            w.writeheader()
            w.writerows(res["rows"])
        print("\n已写入 %s" % os.path.relpath(OUT_CSV, ROOT))
        payload = {"single": {k: v for k, v in res.items() if k != "rows"}}

    jp = arg("--json")
    if jp:
        with open(jp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        print("JSON 已写入 %s" % jp)


if __name__ == "__main__":
    main()
