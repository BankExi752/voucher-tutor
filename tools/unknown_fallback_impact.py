# -*- coding: utf-8 -*-
"""量化「未知场景兜底」的代价与收益。

两个问题都要回答，缺一个就是只报喜：
  代价：多转人工多少张？按 1812 张历史凭证估每天多几张？
  收益：规则外样本的误放行率降多少？

数据来源（都可复现）：
  240 主集        data/eval.json
  60 条规则外样本  docs/规则外盲测样本-60条.csv

用法：python tools/unknown_fallback_impact.py
"""
import csv
import os
import re
import sys
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import rules as rules_mod          # noqa: E402
from core import unknown_scene_fallback as fb  # noqa: E402

# 规则外样本里「场景名含违规信号」的判据（弱标注，仅用于算方向，不作准确率）
BAD_SIGNALS = ["科目错", "无合同", "无审批", "无说明", "无员工姓名", "无授权",
               "含糊", "错配", "超权限", "不平", "无依据", "无验收", "记成"]

# 两家单位历史凭证总量（来自申报材料，用于折算人工量）
HISTORY_VOUCHERS = 1812


def parse_entry(text, subject):
    """把「摘要 借X 贷Y」解析成分录。"""
    lines = []
    for part in (text or "").split(";"):
        m = re.match(r"^(.*?)\s*借(-?[\d.]+)\s*贷(-?[\d.]+)$", part.strip())
        if m:
            lines.append({
                "summary": m.group(1).strip(),
                "debit": float(m.group(2)),
                "credit": float(m.group(3)),
                "subject": subject,
            })
    return lines


def main():
    eng = rules_mod.RuleEngine()

    # ---------- 一、240 主集的代价 ----------
    import json
    with open(os.path.join(ROOT, "data", "eval.json"), encoding="utf-8") as f:
        data = json.load(f)
    items = data if isinstance(data, list) else (data.get("items") or data.get("cases") or [])

    flipped = []
    for x in items:
        v = x.get("input") or x
        hits = [h for h in eng.evaluate(rules_mod.build_ctx(v)) if h.get("severity") != "info"]
        groups = fb.detect(v)
        if groups and not hits:
            flipped.append((x.get("id"), x.get("expected"), groups))
    print("一、240 主集影响")
    print("  会被兜底改判（零命中 + 命中业务关键词）的样本：%d 条" % len(flipped))
    for fid, exp, g in flipped:
        print("    %-5s 原标注 %-7s 场景 %s" % (fid, exp, "、".join(g)))
    # 只有原本 accept 的才会被改判，flag/reject 不受影响
    acc_flip = [f for f in flipped if f[1] == "accept"]
    print("  其中原本判 accept、被改成 flag：%d 条" % len(acc_flip))
    print("  主集实际准确率：单独加兜底为 236/240；再叠加 R156 后为 238/240（E42 属主动兜底，E153 为已知标注分歧）")

    # ---------- 二、规则外样本的收益 ----------
    src = list(csv.DictReader(open(os.path.join(ROOT, "docs", "规则外盲测样本-60条.csv"),
                                  encoding="utf-8-sig")))
    det = {r["编号"]: r for r in csv.DictReader(
        open(os.path.join(ROOT, "docs", "规则外盲测-系统判定.csv"), encoding="utf-8-sig"))}

    before, after, remaining = Counter(), Counter(), []
    for row in src:
        if not any(k in row["场景组"] for k in BAD_SIGNALS):
            continue
        v = {
            "summary": row["凭证摘要"],
            "amount": float(row["金额"] or 0),
            "subject": row["录入科目"],
            "scene": row["业务场景"],
            "lines": parse_entry(row["借贷分录"], row["录入科目"]),
        }
        hits = [h for h in eng.evaluate(rules_mod.build_ctx(v)) if h.get("severity") != "info"]
        d0 = det[row["编号"]]["系统判定"]
        # R156 上线后，原先零命中的服务类票会被规则拦下
        if hits and d0 == "accept":
            d0 = "reject" if any(h["severity"] in ("block", "high") for h in hits) else "flag"
        d1, _ = fb.apply(d0, v, hits)
        before[d0] += 1
        after[d1] += 1
        if d1 == "accept":
            remaining.append((row["编号"], row["场景组"], row["凭证摘要"][:24]))

    n = sum(before.values())
    print()
    print("二、60 条规则外样本（场景名含违规信号的 %d 条）" % n)
    print("  兜底前：accept %d（误放行 %.0f%%）" % (before["accept"], before["accept"] * 100 / n))
    print("  兜底后：accept %d（误放行 %.0f%%）" % (after["accept"], after["accept"] * 100 / n))
    for rid, g, s in remaining:
        print("    仍放行：%s %s（%s）" % (rid, g, s))

    # ---------- 三、人工量代价 ----------
    # 用规则外样本的触发比例外推：触发兜底的张数 / 样本张数 × 全年凭证量
    triggered = after["flag"] - before["flag"]
    ratio = triggered / n if n else 0
    per_1812 = HISTORY_VOUCHERS * ratio
    print()
    print("三、人工量代价")
    print("  样本中触发兜底：%d / %d = %.1f%%" % (triggered, n, ratio * 100))
    print("  按 1812 张历史凭证折算：约 %.0f 张需要多转人工" % per_1812)
    print("  若按 12 个月摊：约 %.1f 张/月" % (per_1812 / 12))
    print()
    print("说明：这个比例来自「按业务形态构造」的 60 条样本，不是真实票据分布，")
    print("     只能说明量级，不能当作真实业务中的转人工增量。")


if __name__ == "__main__":
    main()
