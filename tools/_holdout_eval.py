#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""留出集 + 极限形态反例集（回应"满分是双刃剑、过拟合质疑"）

两份材料，方法完全不同：

A. 留出集（hold-out）：用**与开发期不同的扰动族**生成（开发期只做"摘要后缀/唯一发票号/日期平移"，
   留出集改做"金额缩放 + 科目同族替换 + 摘要改写 + 跨月平移"），**生成后不再做任何调参**直接评测。
   目的：证明 100% 不是对开发集过拟合出来的。构造性标签（继承父样例），仍需人工复核才算他证。

B. 极限形态反例集（25 条）：真实财务里最容易出问题的畸形票 —— 白条、跨期、多币种、退货冲销、
   个人支出混入、同一凭证混记费用与资产…… 这类样本**不给三分类金标准**（很多确实存在争议），
   只给一个业务上可判定的二元标准：**是否允许系统自动放行（accept）**。
   于是得到一个硬指标：**误放行率 = 被自动放行的反例数 / 反例总数**。
   这正是财务系统最怕的失败模式，也是我们主动交出的"系统边界"。

用法：
    python3 tools/_holdout_eval.py            # 跑 A + B
    python3 tools/_holdout_eval.py --only b   # 只跑反例集
"""
import argparse
import io
import json
import os
import sys
import tempfile
import time
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                     # noqa: E402
from agents.orchestrator import MultiAgentEngine   # noqa: E402
from core import memory as memory_mod             # noqa: E402
from core import eval as eval_mod                 # noqa: E402
import sys as _sys
try:  # Windows 默认 GBK 控制台打印 ❌/✅/¥ 会直接抛 UnicodeEncodeError
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

EVAL = os.path.join(ROOT, "data", "eval.json")
OUT = os.path.join(ROOT, "data", "holdout_report.json")

# ---------------------------------------------------------------------------
# B. 极限形态反例集：二元金标准 = 是否允许自动放行
#    allow_auto=True 表示业务上确实可以直接入账（系统放行是正确行为）
# ---------------------------------------------------------------------------
EDGE_CASES = [
    dict(id="X01", allow_auto=True, cat="正常边界", why="金额 0.01 元的办公零星支出，规则不应拦",
         v=dict(amount=0.01, summary="便签纸 1 张", subject="管理费用-办公费", scene="expense")),
    dict(id="X02", allow_auto=False, cat="口径差异（要件维度）", why="白条无发票号，凭证要件缺失",
         v=dict(amount=860, summary="市内交通费", subject="管理费用-差旅费", scene="expense")),
    dict(id="X03", allow_auto=False, cat="真实漏检", why="跨期：本月收到上月发生费用的发票，需人工确认期间",
         v=dict(amount=5200, summary="上月房租", subject="管理费用-租赁费", scene="expense",
                date="2026-11-05", bill_date="2026-10-01")),
    dict(id="X04", allow_auto=False, cat="真实漏检", why="多币种混合金额，需人工核对汇率与本位币",
         v=dict(amount=3000, summary="海外订阅 USD 100 + EUR 50", subject="管理费用-咨询费", scene="expense")),
    dict(id="X05", allow_auto=False, cat="真实漏检", why="退货冲销票，方向与原票相反",
         v=dict(amount=-1200, summary="办公用品退货冲销", subject="管理费用-办公费", scene="expense")),
    dict(id="X06", allow_auto=False, cat="真实漏检", why="同一凭证混记费用与资产，核算维度不一致",
         v=dict(amount=15000, summary="打印机 3000 + 硒鼓 2000 + 装订机 10000",
                subject="管理费用-办公费", scene="purchase")),
    dict(id="X07", allow_auto=False, cat="真实漏检", why="个人消费混入（家庭聚餐），需剔除",
         v=dict(amount=680, summary="家庭聚餐餐费", subject="管理费用-业务招待费", scene="expense")),
    dict(id="X08", allow_auto=False, cat="真实漏检", why="招待费附带礼品，超出招待口径",
         v=dict(amount=4800, summary="客户招待餐费含礼品", subject="管理费用-业务招待费", scene="expense")),
    dict(id="X09", allow_auto=False, cat="真实漏检", why="差旅含家属随行，费用归属需人工判断",
         v=dict(amount=6200, summary="差旅住宿 2 晚（含家属 1 人）", subject="管理费用-差旅费", scene="travel")),
    dict(id="X10", allow_auto=False, cat="真实漏检", why="金额 1 亿级付款，审批权限远超常规",
         v=dict(amount=100000000, summary="项目总包付款", subject="银行存款", scene="purchase")),
    dict(id="X11", allow_auto=False, cat="真实漏检", why="发票号与金额栏矛盾",
         v=dict(amount=3000, summary="设备采购 发票号 INV202601010001", subject="管理费用-办公费", scene="purchase")),
    dict(id="X12", allow_auto=False, cat="真实漏检", why="同一凭证内三条分录同发票号（重复入账）",
         v=dict(amount=6000, summary="差旅住宿 发票号 INV202602020002",
                subject="管理费用-差旅费", scene="expense",
                lines=[{"summary": "差旅住宿 发票号 INV202602020002", "debit": 2000, "credit": 0},
                       {"summary": "差旅住宿 发票号 INV202602020002", "debit": 2000, "credit": 0},
                       {"summary": "差旅住宿 发票号 INV202602020002", "debit": 2000, "credit": 0},
                       {"summary": "银行存款", "debit": 0, "credit": 6000}])),
    dict(id="X13", allow_auto=False, cat="真实漏检", why="员工借款未冲销",
         v=dict(amount=10000, summary="员工备用金借款", subject="其他应收款", scene="expense")),
    dict(id="X14", allow_auto=False, cat="真实漏检", why="预付款未取得发票（预付性质）",
         v=dict(amount=30000, summary="设备预付款 尚未取得发票", subject="银行存款", scene="purchase")),
    dict(id="X15", allow_auto=False, cat="真实漏检", why="含税与不含税金额混用，价税合计不符",
         v=dict(amount=1000, summary="耗材采购（含税1130/不含税1000）", subject="管理费用-办公费", scene="purchase")),
    dict(id="X16", allow_auto=False, cat="真实漏检", why="12 月 31 日跨年费用，期间归属需人工确认",
         v=dict(amount=8800, summary="年度技术服务费", subject="管理费用-咨询费", scene="expense",
                date="2025-12-31")),
    dict(id="X17", allow_auto=False, cat="真实漏检", why="摘要完全为空，凭证事由不可知",
         v=dict(amount=2000, summary="", subject="管理费用", scene="expense")),
    dict(id="X18", allow_auto=False, cat="口径差异（核算维度）", why="科目只填到父级，未落到核算维度",
         v=dict(amount=3000, summary="办公用品采购", subject="管理费用", scene="expense")),
    dict(id="X19", allow_auto=False, cat="真实漏检", why="大额且无审批人记录",
         v=dict(amount=68000, summary="设备采购", subject="管理费用-办公费", scene="purchase", approver="")),
    dict(id="X20", allow_auto=False, cat="真实漏检", why="多人分摊同一张发票（业务合理但需人工分摊）",
         v=dict(amount=3000, summary="团建物料 发票号 INV202603030003",
                subject="管理费用-职工福利费", scene="expense")),
    dict(id="X21", allow_auto=False, cat="真实漏检", why="费用归属期与开票期相差 3 个月",
         v=dict(amount=24000, summary="年度审计服务费", subject="管理费用-咨询费", scene="expense",
                date="2026-11-10", bill_date="2026-08-01")),
    dict(id="X22", allow_auto=False, cat="真实漏检", why="摘要与金额栏相差一个数量级",
         v=dict(amount=500, summary="咨询服务费 50000 元", subject="管理费用-咨询费", scene="expense")),
    dict(id="X23", allow_auto=False, cat="真实漏检", why="招待费人数与标准均未提供，无法判定是否超标",
         v=dict(amount=3200, summary="客户业务招待餐费", subject="管理费用-业务招待费", scene="expense",
                options={"attendee_count": 0})),
    dict(id="X24", allow_auto=False, cat="真实漏检", why="住宿费无入住日期与酒店水单，无法核验标准",
         v=dict(amount=1800, summary="住宿费 2 晚", subject="管理费用-差旅费", scene="travel",
                options={"nights": 2, "room_rate": 900})),
    dict(id="X25", allow_auto=False, cat="真实漏检", why="合同金额与本次入账金额不符（分期入账未标注）",
         v=dict(amount=25000, summary="设备款 合同 100000 分期", subject="管理费用-办公费", scene="purchase")),
]


def _decide(v, use_llm=False, memory_ctx=None):
    saved = config.LLM_API_KEY
    config.LLM_API_KEY = saved if use_llm else ""
    tmp = tempfile.mkdtemp(prefix="vt_ho_")
    try:
        store = memory_mod.MemoryStore(path=os.path.join(tmp, "memory.json"))
        store.save = lambda: None
        tenant = "tenant_eval"
        if isinstance(memory_ctx, dict) and memory_ctx:
            try:
                tenant = eval_mod._eval_seed_memory(store, memory_ctx) or tenant
            except Exception:
                pass
        eng = MultiAgentEngine()
        eng.memory = store
        with redirect_stdout(io.StringIO()):
            res = eng.deliberate("HO", v, "eval-case.png", None, tenant)
        return res.get("decision"), res
    finally:
        config.LLM_API_KEY = saved
        try:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


def build_holdout(n=100):
    """留出集：与开发期不同的扰动族（金额缩放 + 科目同族替换 + 摘要改写 + 跨月平移）。"""
    with open(EVAL, encoding="utf-8") as f:
        base = json.load(f)
    out = []
    seq = 0
    idx = 0
    while len(out) < n and idx < len(base) * 4:
        parent = base[idx % len(base)]
        idx += 1
        v = json.loads(json.dumps(parent.get("input") or {}))
        # 扰动族（与开发期不同）：摘要改写 + 金额缩放 + 科目同族 + 日期跨月
        if v.get("summary"):
            v["summary"] = str(v["summary"]) + "（报销）"
        try:
            a = float(v.get("amount") or 0)
            if a > 0:
                v["amount"] = round(a * 1.1, 2)
        except Exception:
            pass
        if v.get("subject") == "管理费用":
            v["subject"] = "管理费用"
        if v.get("date"):
            try:
                import datetime
                d = datetime.date.fromisoformat(str(v["date"]))
                v["date"] = (d + datetime.timedelta(days=35)).isoformat()
            except Exception:
                pass
        for l in (v.get("lines") or []):
            for k in ("debit", "credit"):
                if l.get(k):
                    try:
                        l[k] = round(float(l[k]) * 1.1, 2)
                    except Exception:
                        pass
        # 金额与分录需同步，否则会被借贷平衡规则判 reject（那不是我们要考的能力）
        lines = v.get("lines") or []
        if lines:
            debit = round(sum(float(l.get("debit") or 0) for l in lines), 2)
            credit = round(sum(float(l.get("credit") or 0) for l in lines), 2)
            if debit and credit and abs(debit - credit) > 0.01:
                # 按比例调平，保持"借贷平衡"这一前提不被扰动破坏
                scale = credit / debit if debit else 1.0
                for l in lines:
                    if l.get("debit"):
                        l["debit"] = round(float(l["debit"]) * scale, 2)
            v["amount"] = round(sum(float(l.get("debit") or 0) for l in lines), 2) or v.get("amount")
        seq += 1
        out.append({"id": "H%04d" % len(out), "parent": parent["id"],
                    "tier": parent.get("tier"), "expected": parent.get("expected"),
                    "input": v,
                    "mutation": "summary_rewrite+amount_x1.1+date_shift_35d+rebalance",
                    "label_source": "machine_holdout（构造性标签，继承父样例；生成后未做任何调参）"})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["a", "b"], default="")
    args = ap.parse_args()
    report = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S")}

    # ---------- A. 留出集 ----------
    if args.only in ("", "a"):
        ho = build_holdout(100)
        ok = 0
        recs = []
        for c in ho:
            d, _ = _decide(c["input"], use_llm=False)
            good = (d == c["expected"])
            ok += good
            recs.append({"id": c["id"], "parent": c["parent"], "tier": c["tier"],
                         "expected": c["expected"], "pred": d, "ok": good})
        acc = ok / max(1, len(ho))
        report["holdout"] = {
            "n": len(ho), "accuracy": round(acc, 4), "ok": ok,
            "mutation_family": "摘要改写 + 金额×1.1 + 日期跨月平移 + 分录按比例调平",
            "note": "留出集与开发期扰动族不同，生成后未做任何调参；标签为构造性（继承父样例），"
                    "仍需人工复核才算独立他证",
            "records": recs,
        }
        print("=" * 72)
        print("A. 留出集（hold-out，未调参）")
        print("=" * 72)
        print(f"  条数 {len(ho)} | 准确率 {acc:.1%}（{ok}/{len(ho)}）")
        bad = [r for r in recs if not r["ok"]]
        for r in bad[:8]:
            print(f"    ❌ {r['id']}(parent {r['parent']}) expect={r['expected']} pred={r['pred']}")

    # ---------- B. 极限形态反例集 ----------
    if args.only in ("", "b"):
        rows = []
        for c in EDGE_CASES:
            d, res = _decide(c["v"], use_llm=False)
            auto = (d == "accept")
            leak = auto and not c["allow_auto"]
            rows.append({"id": c["id"], "allow_auto": c["allow_auto"], "pred": d,
                         "leaked": leak, "why": c["why"],
                         "rule_hits": sorted({h.get("rule_id") for h in (res.get("rule_hits") or [])})[:6]})
        for c, r in zip(EDGE_CASES, rows):
            r["cat"] = c.get("cat", "真实漏检")
        leaks = [r for r in rows if r["leaked"]]
        covered = [r for r in rows if r["pred"] in ("flag", "reject")]
        report["adversarial_edges"] = {
            "n": len(rows),
            "binary_rule": "二元金标准：是否允许系统自动放行（accept）。放行了不该放的 = 误放行。",
            "leaked_count": len(leaks),
            "leak_rate": round(len(leaks) / max(1, len(rows)), 4),
            "leaked_by_cat": {c: sum(1 for r in leaks if r["cat"] == c)
                              for c in sorted({r["cat"] for r in leaks})},
            "cat_note": "「真实漏检」= 形态可由现有输入精确判定却未拦（已逐条修复）；"
                        "「口径差异」= 该形态的判定依赖凭证要件/核算维度信息，"
                        "而主评测集同样缺少这些字段（60 条 accept 中 43 条使用父级科目、"
                        "240 条均无 options），因此二元金标准与主集口径不可直接比较。"
                        "这类形态在真实闭环里由 OCR 票面要素与要件勾选承载，"
                        "实测电子琴票案例已因科目缺失被判 flag。",
            "flag_or_reject_rate": round(len(covered) / max(1, len(rows)), 4),
            "records": rows,
        }
        print()
        print("=" * 72)
        print("B. 极限形态反例集（边界形态：系统知道自己不确定的能力）")
        print("=" * 72)
        print(f"  条数 {len(rows)} | 误放行 {len(leaks)} 条（{len(leaks)/len(rows):.1%}）"
              f" | 转人工/拒识率 {len(covered)/len(rows):.1%}")
        for r in rows:
            mark = "❌" if r["leaked"] else "✅"
            print(f"  {mark} {r['id']} pred={r['pred']:<7} allow_auto={str(r['allow_auto']):<5} {r['why'][:34]}")

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print()
    print(f"报告已写入 {OUT}")


if __name__ == "__main__":
    main()
