# -*- coding: utf-8 -*-
"""真实票据规则外盲标：跑系统判定 + 计算规则外准确率/误放行率/双人一致性。

## 输入

两张标注表（模板见桌面 `规则外盲标-标注表-A.csv` / `-B.csv`），字段：
    编号, 凭证摘要, 金额, 录入科目, 借贷分录, 日期, 业务场景, 你的结论, 理由（一句话）

`借贷分录` 格式：`摘要 借X 贷Y ; 摘要 借X 贷Y`

## 输出

  · 规则外准确率：系统 vs 会计 A、系统 vs 会计 B
  · **误放行率**：会计标 flag/reject 而系统判 accept 的比例（最关键）
  · 误拒率：会计标 accept 而系统判非 accept
  · 双人一致性：会计 A vs 会计 B 的 Cohen's Kappa（证明标注本身可信）
  · 逐条对照表，供人工复核分歧

## 设计原则

  · 系统判定走**生产同源**的 `core.eval._hybrid`，不用简化逻辑；
  · 票据只给内容，不给标签，系统判定与会计标注互不影响；
  · 结论如实输出，负面的也报——不挑好看的写。

用法：
    python tools/ruleout_real_tickets.py 标注表-A.csv 标注表-B.csv
"""
import csv
import os
import re
import sys
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
# 基准日必须晚于票据日期，否则「记账日期落在未来」的规则会把真实票据全判成 reject。
# 评测集用 2024-12-31（对齐账套期末），真实票据可能是任意年份，这里取今天。
os.environ.setdefault("VT_REF_DATE", __import__("datetime").date.today().isoformat())

LABELS = {"accept", "flag", "reject"}


def parse_lines(text, subject):
    """把「摘要 借X 贷Y ; …」解析成分录列表。"""
    out = []
    for part in (text or "").split(";"):
        m = re.match(r"^(.*?)\s*借\s*(-?[\d.]+)\s*贷\s*(-?[\d.]+)\s*$", part.strip())
        if m:
            out.append({
                "summary": m.group(1).strip(),
                "debit": float(m.group(2)),
                "credit": float(m.group(3)),
                "subject": subject,
            })
    return out


def load(path):
    with open(path, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    out = {}
    for r in rows:
        rid = (r.get("编号") or "").strip()
        if not rid:
            continue
        lab = (r.get("你的结论") or "").strip().lower()
        if lab and lab not in LABELS:
            raise SystemExit("%s 第 %s 行的结论「%s」不合法，只能是 accept/flag/reject" % (path, rid, lab))
        out[rid] = {"label": lab, "reason": (r.get("理由（一句话）") or "").strip(), "row": r}
    return out


def build_voucher(row):
    subject = (row.get("录入科目") or "").strip()
    return {
        "summary": (row.get("凭证摘要") or "").strip(),
        "amount": float(row.get("金额") or 0),
        "subject": subject,
        "scene": (row.get("业务场景") or "").strip() or "expense",
        "date": (row.get("日期") or "").strip() or None,
        "lines": parse_lines(row.get("借贷分录"), subject),
    }


def cohen_kappa(a, b):
    """两位标注者的一致性（三分类）。"""
    pairs = [(x, y) for x, y in zip(a, b) if x and y]
    if not pairs:
        return None, 0
    n = len(pairs)
    po = sum(1 for x, y in pairs if x == y) / n
    ca, cb = Counter(x for x, _ in pairs), Counter(y for _, y in pairs)
    pe = sum((ca[k] / n) * (cb[k] / n) for k in LABELS)
    if pe >= 1:
        return 1.0, n
    return (po - pe) / (1 - pe), n


def main():
    if len(sys.argv) < 3:
        raise SystemExit("用法：python tools/ruleout_real_tickets.py 标注表-A.csv 标注表-B.csv")

    from core.eval import _hybrid

    A = load(sys.argv[1])
    B = load(sys.argv[2])
    ids = sorted(set(A) & set(B))
    if not ids:
        raise SystemExit("两张表没有共同的编号，检查 `编号` 列")

    rows, sys_pred = [], {}
    for rid in ids:
        v = build_voucher(A[rid]["row"])
        try:
            pred = _hybrid(v)
        except Exception as e:
            pred = "error:%s" % str(e)[:40]
        sys_pred[rid] = pred
        rows.append({
            "编号": rid,
            "系统判定": pred,
            "会计A": A[rid]["label"],
            "会计B": B[rid]["label"],
            "A 理由": A[rid]["reason"],
            "B 理由": B[rid]["reason"],
            "一致": "是" if A[rid]["label"] == B[rid]["label"] else "分歧",
        })

    # ---- 指标
    def metrics(annotator):
        pairs = [(sys_pred[r["编号"]], r[annotator]) for r in rows if r[annotator]]
        if not pairs:
            return None
        n = len(pairs)
        acc = sum(1 for p, g in pairs if p == g) / n
        should_flag = [(p, g) for p, g in pairs if g in ("flag", "reject")]
        miss = sum(1 for p, g in should_flag if p == "accept")
        should_pass = [(p, g) for p, g in pairs if g == "accept"]
        over = sum(1 for p, g in should_pass if p != "accept")
        return {
            "n": n, "acc": acc,
            "误放行": (miss, len(should_flag), miss / len(should_flag) if should_flag else None),
            "误拒": (over, len(should_pass), over / len(should_pass) if should_pass else None),
        }

    print("=" * 62)
    print("真实票据规则外盲标 · 结果")
    print("=" * 62)
    print("样本 %d 张" % len(rows))

    for who in ("会计A", "会计B"):
        m = metrics(who)
        if not m:
            print("  %s：未标注" % who)
            continue
        print()
        print("%s（%d 张有效）" % (who, m["n"]))
        print("  准确率        %.1f%%" % (m["acc"] * 100))
        if m["误放行"][2] is not None:
            print("  误放行率      %d/%d = %.1f%%  ← 应转人工却放行" % (m["误放行"][0], m["误放行"][1], m["误放行"][2] * 100))
        if m["误拒"][2] is not None:
            print("  误拒率        %d/%d = %.1f%%" % (m["误拒"][0], m["误拒"][1], m["误拒"][2] * 100))

    k, kn = cohen_kappa([A[i]["label"] for i in ids], [B[i]["label"] for i in ids])
    print()
    if k is None:
        print("双人一致性：无法计算（标注不完整）")
    else:
        print("双人一致性 Kappa = %.4f（%d 条）" % (k, kn))
        print("  参考：0.61–0.80 为高度一致，0.41–0.60 为中等一致")

    # ---- 分歧清单
    diff = [r for r in rows if r["一致"] == "分歧"]
    print()
    print("双人分歧 %d 条：" % len(diff))
    for r in diff:
        print("  %s  A=%-6s B=%-6s 系统=%s" % (r["编号"], r["会计A"], r["会计B"], r["系统判定"]))
        if r["A 理由"] or r["B 理由"]:
            print("      A: %s | B: %s" % (r["A 理由"], r["B 理由"]))

    out = os.path.join(ROOT, "docs", "规则外盲标-真实票据-结果.csv")
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print()
    print("逐条对照已写入", os.path.relpath(out, ROOT))


if __name__ == "__main__":
    main()
