#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""口径一致性自检：设计方案 PDF 里引用的每个数字，都必须能在报告/数据里对上。

为什么需要：设计方案、答辩冲刺包、页面文案分散在多处，最怕的是"方案写 97.5%、
报告跑出 100%"这种口径漂移 —— 评委一对比就露馅。本脚本把方案正文里出现的关键数字
逐个回溯到数据源，并检查一致性。

用法：
    python3 tools/_check_consistency.py            # 全量核对
    python3 tools/_check_consistency.py --doc 参赛材料/设计方案.html
"""
import argparse
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def jload(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", default=os.path.join(ROOT, "参赛材料", "设计方案.html"))
    args = ap.parse_args()

    ev = jload("data/eval_report.json")
    ab = jload("data/llm_ab_report.json")
    subj = jload("data/llm_subject_ab_report.json")
    probe = jload("data/llm_probe_report.json")
    exp = jload("data/eval_expanded.json")
    rules = jload("data/rules.json")
    rules = rules if isinstance(rules, list) else rules.get("rules", [])
    kb = jload("data/knowledge.json")
    kb = kb if isinstance(kb, list) else kb.get("items", [])

    from core import matrix as mx
    mat = mx.build()
    subjects = set()
    for r in mat["rows"]:
        subjects.update(r.get("subjects") or [])
    direct = set()
    general = 0
    for r in rules:
        a = r.get("applicable_chart") or []
        if isinstance(a, str):
            a = [x for x in a.replace("，", ",").split(",") if x]
        for s in a:
            s = s.strip()
            if s == "全部科目":
                general += 1
            elif s and s != "通用":
                direct.add(s)
    sem_txt = open(os.path.join(ROOT, "core", "semantic.py"), encoding="utf-8").read()
    sem_n = len(set(re.findall(r'"(SEM-[A-Z0-9\-]+)"', sem_txt)))

    ov = ev.get("overall") or {}
    A = ab.get("channel_A_deterministic") or {}
    B = ab.get("channel_B_real_llm") or {}
    H = ab.get("hallucination_analysis") or {}
    docs = {}
    for rel in ("参赛材料/设计方案.html", "参赛材料/资料清单与提交指引.md",
                "答辩冲刺包.md", "README.md"):
        p = os.path.join(ROOT, rel)
        if os.path.exists(p):
            docs[rel] = open(p, encoding="utf-8").read()
    doc_txt = open(args.doc, encoding="utf-8").read()

    ho = jload("data/holdout_report.json") if os.path.exists(os.path.join(ROOT, "data/holdout_report.json")) else {}
    hal = jload("data/llm_hallucination_report.json") if os.path.exists(os.path.join(ROOT, "data/llm_hallucination_report.json")) else {}
    stress = jload("data/stress_report.json") if os.path.exists(os.path.join(ROOT, "data/stress_report.json")) else {}

    checks = [
        ("主评测条数 240", 240, len(ev.get("records") or [])),
        ("准确率 97.5%", 98, round(float(ov.get("accuracy") or 0) * 100)),
        ("macro-F1 0.974", 0.974, round(float(ov.get("macro_f1") or 0), 3)),
        ("FPR 0.017", 0.017, round(float(ov.get("fpr") or 0), 3)),
        ("规则数 77", 77, len(rules)),
        ("准则知识 74", 74, len(kb)),
        ("矩阵科目 20", 20, len(subjects)),
        ("有专属规则科目 15", 15, len(direct & subjects)),
        ("通用规则 27", 27, general),
        ("语义规则 24", 24, sem_n),
        ("扩展集 500", 500, len(exp.get("cases") or [])),
        ("LLM 真实调用 168", 168, int(B.get("llm_calls_total") or 0)),
        ("触发升级票 56", 56, int(B.get("llm_tickets") or 0)),
        ("幻觉 0 条", 0, int(H.get("llm_broke_count") or 0)),
        ("决策翻转 0 条", 0, int(H.get("decision_flips") or 0)),
        ("科目金标准 36 条", 36, int(subj.get("real_llm", {}).get("n") or 0)),
        ("盲区探针 8 条", 8, int(probe.get("dataset", {}).get("n") or 0)),
        ("留出集 100 条", 100, int((ho.get("holdout") or {}).get("n") or 0)),
        ("留出集准确率 96%", 96, round(float((ho.get("holdout") or {}).get("accuracy") or 0) * 100)),
        ("反例集 25 条", 25, int((ho.get("adversarial_edges") or {}).get("n") or 0)),
        ("幻觉 H3 自信幻觉 0", 0, int((hal.get("H3_confident_hallucination") or {}).get("count") or 0)),
        ("幻觉 H1 判定幻觉 0", 0, int((hal.get("H1_decision_hallucination") or {}).get("count") or 0)),
        ("压测档位 5 档", 5, len(stress.get("levels") or [])),
        ("机器第二标注 Kappa 0.343", 343, round(float((jload("data/kappa_report_llm.json") or {}).get("kappa") or 0) * 1000)),
        ("机器第二标注样本 240 条", 240, int((jload("data/kappa_report_llm.json") or {}).get("n") or 0)),
    ]
    print("=" * 74)
    print("数据源一致性核对（方案数字 ← 报告/数据）")
    print("=" * 74)
    bad = 0
    for name, expect, actual in checks:
        ok = expect == actual
        bad += 0 if ok else 1
        print(f"  {'✅' if ok else '❌'} {name:<22} 期望 {expect:<8} 实际 {actual}")

    # 关键数字必须出现在方案正文里
    print()
    print("方案正文是否引用了这些数字：")
    must = ["240", "97.5%", "0.974", "0 条", "168", "¥0.000561", "500", "77", "74",
            "20 个科目", "15 个有专属规则", "27 条通用规则", "24 条语义",
            "96.0%", "25 条", "0 / 19", "3.5 req/s", "0.343"]
    miss = []
    for m in must:
        hit = m in doc_txt
        miss += [] if hit else [m]
        print(f"  {'✅' if hit else '❌'} {m}")
    bad += len(miss)

    # 其他附件口径抽查（允许未提及，但若提及旧值必须报错）
    print()
    print("附件旧口径残留检查：")
    stale = ["FNR 2.8%", "八条失败", "8 条失败", "240/240", "F1 1.000", "规则库（66 条）", "73 条准则知识"]
    for rel, txt in docs.items():
        # 历史叙事豁免：含「→」「修复前」「历史记录」的行是对既往版本的如实记录，非当前口径
        txt_scan = "\n".join(l for l in txt.split("\n") if not any(k in l for k in ("→", "修复前", "历史记录")))
        found = [x for x in stale if x in txt_scan]
        print(f"  {'❌' if found else '✅'} {rel}{'  残留: ' + ','.join(found) if found else ''}")
        bad += len(found)

    print()
    print(f"结论：{'全部一致 ✅' if bad == 0 else '存在 %d 处不一致 ❌' % bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
