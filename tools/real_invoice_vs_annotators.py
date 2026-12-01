# -*- coding: utf-8 -*-
"""用真实发票 PDF 跑系统，与两位会计的标注逐条比对。

## 为什么重做（第三版，也是正确版）

- 第一版：只把 CSV 里的「凭证摘要」喂给规则引擎 —— 等于人工先把发票翻译成一句话，
  绕过了 OCR 抽取，不是真实链路。
- 第二版：把 8 张抽样发票喂进系统 —— 发现了品名抽取的 bug，但样本太少，
  且没有和标注对上号。
- 本版：把 111 张标注**按金额**映射到解压出来的 43 张发票 PDF（另有 26 张 jpg 截图
  与 2 个 OFD 不在 PDF 比对范围），系统从**票面**抽品名+金额再判定，
  然后与会计 A、会计 B 的标注比对。

## 匹配规则

标注表与发票文件通过**金额**配对（发票文件名里带金额，如「服装374.pdf」= 374 元）。
金额重复的票（如多张 36 元高铁、多张纸尿裤）无法唯一对应，单独统计「未配对」。

用法：
    python tools/real_invoice_vs_annotators.py
"""
import csv
import glob
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VT_REF_DATE", "2026-12-31")

from tools.invoice_pdf_run import parse_invoice   # noqa: E402
from core.eval import _hybrid                     # noqa: E402

# 发票原件默认放仓库内的样例目录；完整 59 张需自备（票据含真实商户与金额，
# 不宜全部入库）。用 --tickets 指定任意目录即可。
DEFAULT_TICKETS = os.path.join(ROOT, "data", "ruleout_real", "tickets")
LABEL_A = os.path.join(ROOT, "data", "ruleout_real", "标注表-A-111张.csv")
LABEL_B = os.path.join(ROOT, "data", "ruleout_real", "标注表-B-111张.csv")


def load_labels(path):
    with open(path, encoding="utf-8-sig") as f:
        return {r["编号"]: r for r in csv.DictReader(f) if r.get("编号")}


def main():
    tickets = DEFAULT_TICKETS
    argv = sys.argv[1:]
    if "--tickets" in argv:
        i = argv.index("--tickets")
        if i + 1 >= len(argv):
            raise SystemExit("--tickets 后面要跟目录路径")
        tickets = argv[i + 1]
    if not os.path.isdir(tickets):
        raise SystemExit(
            "找不到发票目录：%s\n"
            "用法：python tools/real_invoice_vs_annotators.py --tickets <发票目录>\n"
            "      默认读 %s（仓库内仅附少量脱敏样例）" % (tickets, DEFAULT_TICKETS))

    A = load_labels(LABEL_A)
    B = load_labels(LABEL_B)

    # 发票文件：从文件名抽金额
    invoices = []
    all_pdf = sorted(glob.glob(os.path.join(tickets, "**", "*.pdf"), recursive=True))
    print("发票目录：%s（%d 个 PDF）" % (tickets, len(all_pdf)))
    for f in all_pdf:
        m = re.search(r"([\d]+(?:\.[\d]+)?)\.pdf$", os.path.basename(f))
        fname_amt = float(m.group(1)) if m else None
        inv = parse_invoice(f)
        invoices.append({
            "file": os.path.basename(f),
            "fname_amount": fname_amt,
            "amount": inv["amount"],
            "item": inv["item"],
            "date": inv["date"],
            "invoice_no": inv["invoice_no"],
        })

    # 按金额建索引；同金额多张 -> 标记为非唯一
    by_amt = {}
    for iv in invoices:
        key = round(iv["amount"], 2)
        by_amt.setdefault(key, []).append(iv)

    rows, unmatched = [], []
    for rid in sorted(A):
        amt = round(float(A[rid]["金额"] or 0), 2)
        cands = by_amt.get(amt) or []
        if len(cands) != 1:
            unmatched.append((rid, A[rid]["金额"], A[rid]["凭证摘要"][:20],
                              "无对应发票" if not cands else "金额重复 %d 张" % len(cands)))
            continue
        iv = cands[0]
        v = {
            "summary": iv["item"],
            "amount": iv["amount"],
            "subject": A[rid]["录入科目"].split("/")[0] or "管理费用",
            "scene": A[rid]["业务场景"] or "expense",
            "date": iv["date"],
            "invoice_no": iv["invoice_no"],
            "lines": [
                {"summary": iv["item"], "debit": iv["amount"], "credit": 0,
                 "subject": A[rid]["录入科目"].split("/")[0] or "管理费用"},
                {"summary": "银行存款", "debit": 0, "credit": iv["amount"], "subject": "银行存款"},
            ],
        }
        try:
            pred = _hybrid(v)
        except Exception as e:
            pred = "ERROR"
        rows.append({
            "编号": rid,
            "发票文件": iv["file"],
            "票面品名": iv["item"],
            "金额": iv["amount"],
            "系统": pred,
            "会计A": A[rid]["你的结论"],
            "会计B": B.get(rid, {}).get("你的结论", ""),
        })

    n = len(rows)
    print("=" * 78)
    print("真实发票 PDF → 系统判定 vs 两位会计标注")
    print("=" * 78)
    print("比对成功 %d 张；未配对 %d 张（同金额多张或标注无对应发票）" % (n, len(unmatched)))
    if tickets == DEFAULT_TICKETS or n < 50:
        print()
        print("  ⚠️ 当前为**样例目录**（%d 张脱敏样例），只用于验证流程可跑通。" % n)
        print("     完整 59 张的结果见 docs/真实票据双人盲标-111张.md；")
        print("     把完整发票放进任意目录，用 --tickets <目录> 指定即可。")
    print()

    def stat(who):
        pairs = [(r["系统"], r[who]) for r in rows if r[who]]
        if not pairs:
            return None
        acc = sum(1 for p, g in pairs if p == g) / len(pairs)
        should = [(p, g) for p, g in pairs if g in ("flag", "reject")]
        miss = sum(1 for p, g in should if p == "accept")
        ok = [(p, g) for p, g in pairs if g == "accept"]
        over = sum(1 for p, g in ok if p != "accept")
        return dict(n=len(pairs), acc=acc, miss=miss, should=len(should), over=over, ok=len(ok))

    for who in ("会计A", "会计B"):
        s = stat(who)
        if not s:
            continue
        print("%s（%d 张）" % (who, s["n"]))
        print("  准确率   %.1f%%" % (s["acc"] * 100))
        print("  误放行   %d/%d = %.1f%%" % (s["miss"], s["should"], s["miss"] * 100 / s["should"]))
        if s["ok"]:
            print("  误拒     %d/%d = %.1f%%" % (s["over"], s["ok"], s["over"] * 100 / s["ok"]))
        print()

    print("逐条对照：")
    print("%-6s %-8s %-30s %-7s %-7s %-7s" % ("编号", "金额", "票面品名", "系统", "会计A", "会计B"))
    for r in rows:
        print("%-6s %-8.2f %-30s %-7s %-7s %-7s" % (
            r["编号"], r["金额"], r["票面品名"][:28], r["系统"], r["会计A"], r["会计B"]))

    if unmatched:
        print()
        print("未配对 %d 张：" % len(unmatched))
        for u in unmatched[:15]:
            print("  %-6s %-8s %-20s %s" % u)


if __name__ == "__main__":
    main()
