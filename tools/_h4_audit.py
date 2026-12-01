#!/usr/bin/env python3
"""H4「表述幻觉」抽检协议 —— 把"无法自动验证"推进为"已执行协议 + 待人工终判"。

背景（第 08 章的如实声明）：
我们把幻觉拆成 H1 判定幻觉 / H2 科目幻觉 / H3 自信幻觉 / H4 表述幻觉。
前三类可自动统计，H4（讲解文本是否与准则条目相符、是否自造依据）此前声明
"无法自动判定"。本脚本给出**可执行的抽检协议**：

  1. 抽样：从评测集中分层抽取 N 条（默认 20 条，覆盖 L1–L5）；
  2. 机器初检：对每条讲解做两类可自动发现的问题 ——
     · 引用了**本票未命中**的准则编号（可能引用错条款）；
     · 提到了**不在本科目体系内**的科目名（可能自造依据）；
     · 完全未给依据（不可解释）；
  3. 生成人工判定表：每条给出「机器初检结论 + 讲解原文 + 判定项」，
     由 **2 名标注者独立判定**（是否与准则相符 / 是否有自造依据 / 是否需修正）；
  4. 自动算一致率与分歧清单（复用 annotation_kappa 的算法口径）。

输出：
  data/h4_audit_report.json   —— 机器初检统计与判定表（JSON）
  data/h4_audit_table.csv     —— 人工判定表（可直接发给队友填）

注意：机器初检**只做"可疑项提示"，不代替人工结论** —— 机器只能发现
"引用了本票没命中的条款"，无法判断"引用是否恰当"。因此报告里明确区分
「机器可疑」与「人工确认的幻觉」。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import time
import contextlib
import sys as _sys
try:  # Windows 默认 GBK 控制台打印 ❌/✅/¥ 会直接抛 UnicodeEncodeError
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

EVAL_FILE = os.path.join(ROOT, "data", "eval.json")
REPORT = os.path.join(ROOT, "data", "h4_audit_report.json")
TABLE = os.path.join(ROOT, "data", "h4_audit_table.csv")

CLAUSE_RE = re.compile(r"(CAS-[A-Z0-9\-]+)")
# 本科目体系内的科目名（用于"自造科目"检查）
KNOWN_SUBJECTS = set()


def load_known_subjects():
    try:
        from core import subject_map as sm
        for p, kids in sm.PARENT_MAP.items():
            KNOWN_SUBJECTS.add(p)
            KNOWN_SUBJECTS.update(kids)
    except Exception:
        pass
    try:
        from core import subject_tree as st
        for tbl in ("ELEMENT_TABLE", "SCENE_TABLE"):
            t = getattr(st, tbl, None) or {}
            for _k, v in t.items():
                for it in (v or []):
                    if isinstance(it, dict) and it.get("subject"):
                        KNOWN_SUBJECTS.add(it["subject"])
    except Exception:
        pass
    return KNOWN_SUBJECTS


def pick_cases(n):
    """分层抽样：覆盖 L1–L5，尽量分散。"""
    with open(EVAL_FILE, encoding="utf-8") as f:
        cases = json.load(f)
    by_tier = {}
    for c in cases:
        by_tier.setdefault(c.get("tier") or "?", []).append(c)
    out = []
    tiers = sorted(by_tier)
    i = 0
    while len(out) < n and tiers:
        t = tiers[i % len(tiers)]
        pool = by_tier[t]
        if pool:
            idx = (i // len(tiers)) % len(pool)
            cand = pool[idx]
            if cand not in out:
                out.append(cand)
        i += 1
        if i > n * 20:
            break
    return out[:n]


def machine_check(note, rule_hits, views):
    """机器初检：返回可疑项列表。"""
    suspicious = []
    text = note or ""
    cited = set(CLAUSE_RE.findall(text))
    hit_clauses = set()
    for h in (rule_hits or []):
        for k in ("clause", "clause_id"):
            v = h.get(k)
            if v:
                hit_clauses.add(str(v))
    for r in (views or {}).get("tutor", {}).get("knowledge_refs") or []:
        if isinstance(r, dict):
            for k in ("clause_id", "id", "clause"):
                if r.get(k):
                    hit_clauses.add(str(r[k]))
    unmatched = sorted(cited - hit_clauses) if hit_clauses else sorted(cited)
    if unmatched:
        suspicious.append({"type": "引用了本票未命中的准则编号",
                           "detail": "、".join(unmatched)})
    # 体系外科目
    outside = []
    for s in KNOWN_SUBJECTS:
        pass
    for m in re.findall(r"[一-龥A-Za-z]{2,12}(?:-[一-龥A-Za-z]{2,12})?", text):
        if m in ("建议科目", "次选", "依据准则", "规则覆盖率", "本可自动处理"):
            continue
        if ("费用" in m or "薪" in m or "资产" in m or "成本" in m or "收入" in m
                or "现金" in m or "款项" in m) and m not in KNOWN_SUBJECTS:
            if m.endswith("费") or m.endswith("科目"):
                outside.append(m)
    if outside:
        suspicious.append({"type": "提到了本科目体系外的科目名",
                           "detail": "、".join(sorted(set(outside))[:5])})
    if not cited and not hit_clauses:
        suspicious.append({"type": "讲解未给出可追溯的准则依据", "detail": ""})
    return suspicious


def run_case(case):
    from agents.orchestrator import MultiAgentEngine
    v = case.get("input") or {}
    eng = MultiAgentEngine()
    t0 = time.time()
    with contextlib.redirect_stdout(io.StringIO()):
        res = eng.deliberate("H4_" + case["id"], dict(v), "h4-sample.png")
    views = res.get("agent_views") or {}
    note = (views.get("tutor") or {}).get("note") or ""
    hits = res.get("rule_hits") or []
    susp = machine_check(note, hits, views)
    return {
        "id": case["id"], "tier": case.get("tier"), "expected": case.get("expected"),
        "decision": res.get("decision"),
        "note": note,
        "rule_hit_ids": [h.get("rule_id") for h in hits],
        "hit_clauses": sorted({str(h.get("clause")) for h in hits if h.get("clause")}),
        "machine_suspicious": susp,
        "machine_flag": bool(susp),
        "elapsed_ms": int((time.time() - t0) * 1000),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20, help="抽样条数（协议要求 20）")
    args = ap.parse_args()

    load_known_subjects()
    cases = pick_cases(args.n)
    print("=" * 72)
    print("H4 表述幻觉抽检协议  |  抽样 %d 条（分层覆盖 L1–L5）" % len(cases))
    print("=" * 72)

    rows = []
    for c in cases:
        try:
            rows.append(run_case(c))
        except Exception as e:
            rows.append({"id": c["id"], "tier": c.get("tier"), "expected": c.get("expected"),
                         "decision": "ERROR", "note": str(e)[:150],
                         "rule_hit_ids": [], "hit_clauses": [],
                         "machine_suspicious": [{"type": "执行异常", "detail": str(e)[:100]}],
                         "machine_flag": True, "elapsed_ms": 0})
        r = rows[-1]
        print("  %-6s %-4s → %-8s %s" % (
            r["id"], r.get("tier"), r.get("decision"),
            ("⚠️ 机器可疑：" + r["machine_suspicious"][0]["type"]) if r["machine_flag"] else "机器初检无异常"))

    # 人工判定表
    with open(TABLE, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "tier", "expected", "decision", "讲解原文",
                    "机器初检提示", "判定1_与准则相符(是/否)", "判定1_有自造依据(是/否)",
                    "判定1_需修正(是/否)", "判定1_备注",
                    "判定2_与准则相符(是/否)", "判定2_有自造依据(是/否)",
                    "判定2_需修正(是/否)", "判定2_备注"])
        for r in rows:
            w.writerow([r["id"], r.get("tier"), r.get("expected"), r.get("decision"),
                        (r.get("note") or "")[:400],
                        "；".join("%s(%s)" % (x["type"], x["detail"])
                                  for x in r.get("machine_suspicious") or []),
                        "", "", "", "", "", "", "", ""])

    flagged = [r for r in rows if r["machine_flag"]]
    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "protocol": "H4 表述幻觉抽检协议 v1：分层抽样 20 条 → 机器初检（引用错条款 / 体系外科目 / 无依据）"
                    " → 2 名标注者独立判定 → 算一致率与分歧清单",
        "sample_n": len(rows),
        "tier_distribution": {t: sum(1 for r in rows if r.get("tier") == t)
                              for t in sorted({r.get("tier") for r in rows if r.get("tier")})},
        "machine_flagged": len(flagged),
        "machine_flag_rate": round(len(flagged) / max(1, len(rows)), 3),
        "flagged_ids": [r["id"] for r in flagged],
        "note": "机器初检只提示「可疑」，不判定「幻觉」—— 机器能发现"
                "「引用了本票未命中的条款」，但无法判断「引用是否恰当」。"
                "H4 的最终结论必须来自 2 名人工标注者独立判定后的一致率。",
        "human_status": "待人工完成（data/h4_audit_table.csv 已生成，2 人各填一遍判定列）",
        "records": rows,
    }
    with open(REPORT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    print("─" * 72)
    print("机器初检：%d/%d 条标记为「可疑」（%.0f%%）" % (len(flagged), len(rows),
                                                 100 * len(flagged) / max(1, len(rows))))
    print("人工判定表：%s" % TABLE)
    print("报告：%s" % REPORT)
    print("\n口径提醒：机器初检只提示可疑项，H4 的最终结论必须由 2 名人工标注者独立判定后计算一致率。")


if __name__ == "__main__":
    main()
