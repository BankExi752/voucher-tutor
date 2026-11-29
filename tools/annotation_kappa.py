#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双人独立标注工具链：生成第二标注表 + 计算 Cohen's Kappa

回应评审质疑「评测集为自建、单人标注无 Kappa」。做法是**把人工标注流程工程化**，
而不是假装已经有第二个人标过：

  1) template  —— 以主评测集 data/eval.json 为输入，生成第二标注者的空白表
                  data/annotation_B_template.csv（含凭证要素与标注指引，附机器预填建议列，
                  标注者只需逐条确认/修改 —— 预填只是草稿，Kappa 只统计最终提交值）
  2) kappa    —— 两人各交一份 CSV（id,label），自动算 Cohen's Kappa、一致率、
                  分歧清单与混淆矩阵；分歧样本可直接回到系统里复核

用法：
    python tools/annotation_kappa.py template
    python tools/annotation_kappa.py kappa --a data/annotation_A.csv --b data/annotation_B.csv
    python tools/annotation_kappa.py check --b data/annotation_B.csv

CSV 格式（最简）： id,label     label ∈ {accept, flag, reject}
"""
import argparse
import csv
import json
import os
import sys
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL = os.path.join(ROOT, "data", "eval.json")
TPL = os.path.join(ROOT, "data", "annotation_B_template.csv")
LABELS = ("accept", "flag", "reject")

GUIDE = {
    "accept": "合规，可入账：规则全部通过，且票面与录入一致、无超限、无审批缺失",
    "flag": "存疑，必须转人工：存在规则命中/口径不一致/要素不足，系统不得自行拍板",
    "reject": "不予通过：借贷不平、注入攻击、超硬性限额等确定性违规",
}


def _load_cases():
    with open(EVAL, encoding="utf-8") as f:
        cases = json.load(f)
    out = []
    for c in cases:
        v = c.get("input") or {}
        lines = v.get("lines") or []
        desc = "；".join(
            "%s 借%.2f贷%.2f" % (str(l.get("summary") or "")[:24],
                                 float(l.get("debit") or 0), float(l.get("credit") or 0))
            for l in lines if float(l.get("debit") or 0) or float(l.get("credit") or 0))
        out.append({
            "id": c["id"],
            "tier": c.get("tier", ""),
            "klass": c.get("klass") or "business",
            "amount": v.get("amount", ""),
            "subject": v.get("subject", ""),
            "scene": v.get("scene", ""),
            "summary": (v.get("summary") or "")[:60],
            "lines": desc[:120],
            "hint": c.get("basis", "")[:160],
        })
    return out


def cmd_template(args):
    cases = _load_cases()
    with open(TPL, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "tier", "amount", "subject", "scene", "summary", "lines",
                    "机器预填建议(可改)", "第二标注者结论(accept/flag/reject)", "第二标注者备注"])
        for c in cases:
            w.writerow([c["id"], c["tier"], c["amount"], c["subject"], c["scene"],
                        c["summary"], c["lines"], "", "", ""])
    print("已生成第二标注表：%s（%d 条）" % (TPL, len(cases)))
    print("\n标注指引（贴在旁边给标注者看）：")
    for k, v in GUIDE.items():
        print("  %-7s %s" % (k, v))
    print("\n注意：机器预填列只是草稿，Kappa 只统计「第二标注者结论」列；")
    print("      两人必须独立判断（第二标注者不要先看第一标注者的结论）。")


def _read_labels(path):
    out = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        label_col = None
        for cand in ("label", "第二标注者结论", "结论", "expected"):
            if cand in (r.fieldnames or []):
                label_col = cand
                break
        if not label_col:
            print("错误：CSV 里找不到结论列（可用列名：id,label）")
            sys.exit(2)
        for row in r:
            cid = (row.get("id") or "").strip()
            val = (row.get(label_col) or "").strip().lower()
            if cid:
                out[cid] = val
    return out


def cmd_check(args):
    b = _read_labels(args.b)
    bad = {k: v for k, v in b.items() if v and v not in LABELS}
    missing = [c["id"] for c in _load_cases() if c["id"] not in b]
    print("B 表已填 %d 条 | 取值非法 %d 条 | 未填 %d 条" % (len(b), len(bad), len(missing)))
    if bad:
        print("非法取值示例：", list(bad.items())[:5])
    if missing:
        print("未填示例：", missing[:10])
    print("可标注条数：", len(b) - len([v for v in bad.values() if v]))


def cmd_kappa(args):
    a = _read_labels(args.a)
    b = _read_labels(args.b)
    ids = sorted(set(a) & set(b))
    ids = [i for i in ids if a.get(i) in LABELS and b.get(i) in LABELS]
    n = len(ids)
    if n < 2:
        print("有效重叠样本不足（%d 条），无法计算 Kappa" % n)
        sys.exit(2)
    agree = sum(1 for i in ids if a[i] == b[i])
    po = agree / n
    ca, cb = Counter(a[i] for i in ids), Counter(b[i] for i in ids)
    pe = sum((ca[l] / n) * (cb[l] / n) for l in LABELS)
    kappa = (po - pe) / (1 - pe) if (1 - pe) else 0.0
    # 类别一致性（每类 F1 与混淆矩阵）
    per = {}
    for l in LABELS:
        tp = sum(1 for i in ids if a[i] == l and b[i] == l)
        fp = sum(1 for i in ids if a[i] != l and b[i] == l)
        fn = sum(1 for i in ids if a[i] == l and b[i] != l)
        prec = tp / (tp + fp) if (tp + fp) else 0.0
        rec = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
        per[l] = {"support_a": ca[l], "support_b": cb[l], "f1": round(f1, 4)}
    dis = [{"id": i, "A": a[i], "B": b[i]} for i in ids if a[i] != b[i]]

    print("=" * 60)
    print("双人标注一致性报告")
    print("=" * 60)
    print("有效样本 n = %d | 一致 %d 条 | 观察一致率 Po = %.3f" % (n, agree, po))
    print("期望一致率 Pe = %.3f" % pe)
    print("Cohen's Kappa = %.3f" % kappa)
    if kappa >= 0.8:
        lvl = "强一致（几乎可直接采信）"
    elif kappa >= 0.6:
        lvl = "中等一致（分歧需复核）"
    elif kappa >= 0.4:
        lvl = "一般一致（需对齐标注口径）"
    else:
        lvl = "弱一致（口径需重新对齐）"
    print("一致性水平：%s" % lvl)
    print()
    print("各类别一致性：")
    for l, v in per.items():
        print("  %-7s A支持 %3d  B支持 %3d  F1 %.3f" % (l, v["support_a"], v["support_b"], v["f1"]))
    print()
    print("混淆矩阵（行=A 第一标注，列=B 第二标注）：")
    print("        " + "".join("%9s" % l for l in LABELS))
    for la in LABELS:
        row = "".join("%9d" % sum(1 for i in ids if a[i] == la and b[i] == lb) for lb in LABELS)
        print("  %-7s%s" % (la, row))
    print()
    if dis:
        print("分歧 %d 条（建议逐条回看）：" % len(dis))
        for d in dis[:20]:
            print("  %s: A=%s  B=%s" % (d["id"], d["A"], d["B"]))
    out = {"n": n, "agree": agree, "po": round(po, 4), "pe": round(pe, 4),
           "kappa": round(kappa, 4), "level": lvl, "per_label": per,
           "disagreements": dis}
    with open(os.path.join(ROOT, "data", "kappa_report.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("\n报告已写入 data/kappa_report.json")


def _kappa_pair(x, y):
    """两列标签的 (n, agree, po, pe, kappa)，与 cmd_kappa 同一公式。"""
    n = len(x)
    agree = sum(1 for a, b in zip(x, y) if a == b)
    po = agree / n
    cx, cy = Counter(x), Counter(y)
    pe = sum((cx[l] / n) * (cy[l] / n) for l in LABELS)
    return n, agree, po, pe, ((po - pe) / (1 - pe) if (1 - pe) else 1.0)


def cmd_tri(args):
    """三方在重叠子集上的一致性：回答"分歧是不是 A 单方面偏严"。

    为什么单独算这一组：人工一致性只能用 A×D，但**"A 是否比另外两方都严"是个可算的事实**。
    如果 C（AI 辅助）与 D（人工独立）在 A 不同意的条目上彼此同意，说明分歧不是随机噪声，
    而是 A 的阈值口径偏保守 —— 这比单纯报一个 0.6020 更能支撑"评测基准取严口径"的说法。
    """
    a = _read_labels(args.a)
    b = _read_labels(args.b)
    c = _read_labels(args.c)
    ids = sorted(set(a) & set(b) & set(c))
    ids = [i for i in ids if all(d.get(i) in LABELS for d in (a, b, c))]
    n = len(ids)
    if n < 2:
        print("三方重叠样本不足（%d 条）" % n)
        sys.exit(2)

    pairs = {}
    for name, x, y in (("A×B", a, b), ("A×C", a, c), ("B×C", b, c)):
        nx, agree, po, pe, kp = _kappa_pair([x[i] for i in ids], [y[i] for i in ids])
        pairs[name] = {"n": nx, "agree": agree, "po": round(po, 4),
                       "pe": round(pe, 4), "kappa": round(kp, 4)}

    triple = [i for i in ids if a[i] == b[i] == c[i]]
    maj = []
    for i in ids:
        cnt = Counter([a[i], b[i], c[i]])
        maj.append(cnt.most_common(1)[0][0])
    a_vs_maj = sum(1 for i, m in zip(ids, maj) if a[i] == m)
    at_least_two = sum(1 for i in ids if len({a[i], b[i], c[i]}) < 3
                       or Counter([a[i], b[i], c[i]]).most_common(1)[0][1] >= 2)

    # 分歧归因：A 与另两方都不同 / 仅 A 与 B 不同 / 仅 A 与 C 不同 / 仅 B 与 C 不同
    only_a = [i for i in ids if a[i] != b[i] and a[i] != c[i]]
    a_b = [i for i in ids if a[i] != b[i] and a[i] == c[i]]
    a_c = [i for i in ids if a[i] != c[i] and a[i] == b[i]]
    b_c = [i for i in ids if b[i] != c[i] and a[i] != b[i] and a[i] != c[i]]

    print("=" * 60)
    print("三方标注一致性报告（重叠子集 n=%d）" % n)
    print("=" * 60)
    for name, v in pairs.items():
        print("  %-5s 一致 %3d/%d  Po %.3f  Pe %.3f  Kappa %.4f"
              % (name, v["agree"], n, v["po"], v["pe"], v["kappa"]))
    print()
    print("三方完全一致 %d/%d = %.1f%% ｜ 至少两方一致 %d/%d = %.1f%%"
          % (len(triple), n, 100.0 * len(triple) / n, at_least_two, n, 100.0 * at_least_two / n))
    print("三方多数票与 A 相同 %d/%d = %.1f%%" % (a_vs_maj, n, 100.0 * a_vs_maj / n))
    print()
    print("分歧归因：")
    print("  A 与另两方都不同（A 单方异议）      %d 条" % len(only_a))
    print("  A 与 B 不同、A 与 C 相同            %d 条" % len(a_b))
    print("  A 与 C 不同、A 与 B 相同            %d 条" % len(a_c))
    print("  三方各不相同                        %d 条" % len(b_c))
    if only_a:
        print("  A 单方异议清单：")
        for i in only_a:
            print("    %s  A=%s  B=%s  C=%s" % (i, a[i], b[i], c[i]))

    out = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n": n,
        "files": {"A": os.path.relpath(args.a, ROOT), "B": os.path.relpath(args.b, ROOT),
                  "C": os.path.relpath(args.c, ROOT)},
        "pairs": pairs,
        "triple_agree": {"count": len(triple), "rate": round(len(triple) / n, 4)},
        "at_least_two": {"count": at_least_two, "rate": round(at_least_two / n, 4)},
        "majority_vs_A": {"count": a_vs_maj, "rate": round(a_vs_maj / n, 4)},
        "attribution": {
            "A_alone_differs": only_a,
            "A_vs_B_only": a_b,
            "A_vs_C_only": a_c,
            "all_three_differ": b_c,
        },
        "note": "人工一致性仍以 A×B（人工独立盲标，60 条，Kappa 0.6020）为准；"
                "C 为 AI 辅助 + 人工审阅，本报告只用它做分歧归因，不把 B×C 或 A×C 当作人工一致性。",
    }
    out_path = os.path.join(ROOT, "data", "kappa_triple_report.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("\n报告已写入 %s" % os.path.relpath(out_path, ROOT))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("template")
    k = sub.add_parser("kappa")
    k.add_argument("--a", default=os.path.join(ROOT, "data", "annotation_A.csv"))
    k.add_argument("--b", default=os.path.join(ROOT, "data", "annotation_B.csv"))
    t = sub.add_parser("tri")
    t.add_argument("--a", default=os.path.join(ROOT, "data", "annotation_A.csv"))
    t.add_argument("--b", default=os.path.join(ROOT, "data", "annotation_D_independent.csv"),
                   help="人工独立标注（D），三方中的 B")
    t.add_argument("--c", default=os.path.join(ROOT, "data", "annotation_C_ai_independent.csv"),
                   help="AI 辅助 + 人工审阅标注（C）")
    ck = sub.add_parser("check")
    ck.add_argument("--b", default=os.path.join(ROOT, "data", "annotation_B.csv"))
    args = ap.parse_args()
    {"template": cmd_template, "kappa": cmd_kappa, "check": cmd_check,
     "tri": cmd_tri}[args.cmd](args)


if __name__ == "__main__":
    main()
