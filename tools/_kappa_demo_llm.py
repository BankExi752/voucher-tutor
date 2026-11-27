#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""机器第二标注者：用大模型独立复核一遍主评测集，与人工标注算 Cohen's Kappa

目的与边界（务必看清）：
  * 目的 —— 让"双人标注 + Kappa"这条他证路径**当场可演示**：工具链能跑通、流程能走完、
    分歧清单能产出、评委能看到大致一致量级。
  * 边界 —— 本脚本产出的 B 表是**机器标注**（deepseek-chat 独立判断），**不是人工第二标注者**。
    它不能替代真人复核，Kappa 数值也**不能**当作"人工一致性"对外宣称。
    真正的 L2 级他证仍需队友用 tools/annotation_kappa.py 独立标一遍（人工版工具已就绪）。

纪律：调用模型时**不传入**第一标注者的标签（expected / basis），只给凭证要素 + 判定标准，
      保证"独立判断"。一致性统计由 tools/annotation_kappa.py 的同一套算法完成。

用法：
    python3 tools/_kappa_demo_llm.py                # 全量 240 条
    python3 tools/_kappa_demo_llm.py --limit 60     # 快跑
输出：
    data/annotation_B_llm.csv     机器第二标注表（格式与人工表一致，可直接替换使用）
    data/kappa_report_llm.json    一致性报告（自动调用同一套 Kappa 算法）
"""
import argparse
import csv
import io
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                     # noqa: E402
from llm import client as llc                      # noqa: E402

EVAL = os.path.join(ROOT, "data", "eval.json")
OUT_CSV = os.path.join(ROOT, "data", "annotation_B_llm.csv")

SYSTEM = """你是资深财务复核专家，负责对一张记账凭证独立给出复核结论标签。
只输出 JSON，不要任何解释。

标签定义（三选一）：
- "reject"：不予通过。存在确定性违规：借贷不平衡、命中高危/阻断级规则、票据重复入账、票面与录入矛盾等。
- "flag"：  存疑，必须转人工。规则有命中但不足以直接拒识，或要素不足、口径不一致、语义歧义、金额接近限额等。
- "accept"：合规，可入账。规则全部通过、票面与录入一致、无超限、无要件缺失。

判定要点：
1. 先看借贷是否平衡，不平一律 reject。
2. 再看分录摘要与科目是否匹配（科目明显错误→flag）。
3. 再看场景与要素是否匹配（差旅/招待/办公/采购等），是否缺少审批或要件（缺关键要件→flag）。
4. 完全没有问题且要素充分才给 accept；有疑点一律 flag，不要凭感觉给 accept。
"""

USER_TMPL = ("金额：{amount} 元\n会计科目：{subject}\n业务场景：{scene}\n记账日期：{date}\n"
             "分录：\n{lines}\n\n请给出标签 JSON：{{\"label\":\"accept|flag|reject\"}}")


def _cases():
    with open(EVAL, encoding="utf-8") as f:
        return json.load(f)


def _label_of(case):
    v = case.get("input") or {}
    lines = []
    for l in (v.get("lines") or []):
        lines.append("  - %s 借%.2f 贷%.2f" % (str(l.get("summary") or "")[:40],
                                              float(l.get("debit") or 0),
                                              float(l.get("credit") or 0)))
    user = USER_TMPL.format(amount=v.get("amount"), subject=v.get("subject") or "(空)",
                             scene=v.get("scene"), date=v.get("date") or "(未提供)",
                             lines="\n".join(lines) or "  (无)")
    r = llc.llm_chat(SYSTEM, user, purpose="kappa_second_annotator")
    txt = (r.get("text") or "").strip()
    lab = ""
    try:
        data = json.loads(txt[txt.find("{"):txt.rfind("}") + 1])
        lab = str(data.get("label") or "").strip().lower()
    except Exception:
        for k in ("accept", "flag", "reject"):
            if k in txt.lower():
                lab = k
                break
    if lab not in ("accept", "flag", "reject"):
        lab = "flag"          # 拿不准时保守（转人工），与系统策略一致
    return lab, r.get("mode")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    cases = _cases()
    if args.limit:
        cases = cases[: args.limit]
    print("机器第二标注者：%s | 样本 %d 条" % (config.LLM_MODEL, len(cases)))
    print("纪律：只给凭证要素与标签定义，**不传第一标注者的结论**\n")

    rows = []
    t0 = time.time()
    for i, c in enumerate(cases, 1):
        lab, mode = _label_of(c)
        rows.append({"id": c["id"], "label": lab})
        if i % 20 == 0:
            print("  已标 %d/%d（%.0fs）" % (i, len(cases), time.time() - t0))

    with open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "label"])
        for r in rows:
            w.writerow([r["id"], r["label"]])
    print("\nB 表已写入：%s" % OUT_CSV)

    # 用与人工标注完全相同的算法算 Kappa
    import subprocess
    cmd = [sys.executable, os.path.join(ROOT, "tools", "annotation_kappa.py"), "kappa",
           "--a", os.path.join(ROOT, "data", "annotation_A.csv"), "--b", OUT_CSV]
    subprocess.run(cmd, cwd=ROOT)
    # 结论里标注这是机器标注
    rep_path = os.path.join(ROOT, "data", "kappa_report.json")
    if os.path.exists(rep_path):
        rep = json.load(open(rep_path, encoding="utf-8"))
        rep["annotator_B"] = "machine (deepseek-chat)，非人工第二标注者"
        rep["disclaimer"] = ("本报告用于演示『双人标注 + Kappa』工具链可跑通；"
                             "数值不能当作人工一致性对外宣称。真正的 L2 他证需队友独立人工标注。")
        with open(os.path.join(ROOT, "data", "kappa_report_llm.json"), "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=1)
        print("\n已另存 data/kappa_report_llm.json（含机器标注声明）")


if __name__ == "__main__":
    main()
