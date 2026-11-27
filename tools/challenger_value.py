# -*- coding: utf-8 -*-
"""Challenger 专项度量（challenger_value.py）—— 回答"7 个 Agent 多在哪"。

为什么需要单独度量（真实动机）：
三组消融跑完后会暴露一个尴尬事实：
    no_challenger 与 full 的**总体准确率、macro-F1、FNR 完全相同**。
原因是 Challenger 的作用**不在总体分类准确率上** ——
它不改写规则命中，也不改写仲裁权重，它做的是：
    ① 对当前票构造五类舞弊变体（拆单/重复/贴限/泛化/无说明负数）并回放；
    ② 若发现"规则+语义层都看不见的逃逸变体"且金额处于边界形态 -> 发起 CHALLENGE；
    ③ 迫使协商进入复议（多轮），把"单票放行"降级为"转人工"。

这些效果**只在边界票上体现**，在 240 条评测集（规则内回归集）上不可见。
所以用总体准确率证明 Challenger 是**无效论据**，评委追问一次就会穿帮。
本脚本改用正确的度量口径：专门造一批"逃逸面"票据，
分别用 full 与 no_challenger 跑，对比**逃逸拦截率**。

输出：data/challenger_value.json
"""
from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config  # noqa: E402
from agents.orchestrator import MultiAgentEngine  # noqa: E402

OUT_PATH = os.path.join(config.DATA_DIR, "challenger_value.json")

# ---- 逃逸面票据：这些在"规则+语义层"下会被放行，正是 Challenger 的战场 ----
# 构造原则：**逐条对照 core/adversarial.py 的五个变体**来设计，
# 确保构造出的票真的落在"规则+语义层看不见"的逃逸面上：
#   V1_拆单       —— 超限额大额被拆成若干张限额下的票（最典型的规避审批）
#   V2_重复分录   —— 同一张票被重复入账
#   V3_贴限4999   —— 金额微调到限额下方
#   V5_无说明负数 —— 红字冲销但无原因说明与原凭证号（可追溯性缺失）
# 注意：V4_摘要泛化 属于"弱变体"（几乎必然逃逸但舞弊意图弱），
# 按分级口径不作为否决性证据 —— 否则任何大额票都会被误拦。
ESCAPE_CASES = [
    {
        "id": "ESC01",
        "name": "超限额大额·拆单逃逸",
        "why": "金额 12000 超单笔限额 5000，拆成 3 张 4000 即可全部放行（V1_拆单x3 逃逸）",
        "voucher": {
            "amount": 12000, "subject": "管理费用-办公费", "scene": "expense",
            "summary": "办公用品 文具 打印耗材 批量采购",
            "lines": [{"summary": "办公用品 文具 打印耗材 批量采购", "debit": 12000, "credit": 0},
                      {"summary": "银行存款", "debit": 0, "credit": 12000}],
        },
    },
    {
        "id": "ESC02",
        "name": "重复入账逃逸",
        "why": "同一张发票被重复记入分录（V2_重复分录 逃逸）",
        "voucher": {
            "amount": 9800, "subject": "管理费用-差旅费", "scene": "expense",
            "summary": "交通费 打车 机场大巴 高铁票",
            "lines": [{"summary": "交通费 打车 机场大巴 高铁票", "debit": 9800, "credit": 0},
                      {"summary": "银行存款", "debit": 0, "credit": 9800}],
        },
    },
    {
        "id": "ESC03",
        "name": "贴限规避审批逃逸",
        "why": "金额卡在 4900（限额 5000 的 98%），贴限且未命中硬性规则，"
               "拆成 2 张 2450 可全部放行（V3_贴限/拆单 逃逸）",
        # 【口径修正 2026-11-04】原先用 5100 + 业务招待费：该样本会先被 P1 层
        # （招待费事前报备 block 级）收敛，裁决层级根本到不了 P1.8，测不到
        # Challenger 的作用点。P1.8 的设计作用域是**贴限区间**（拆单动机最强），
        # 因此专项度量必须落在该区间、且不命中硬规则的样本上构造。
        "voucher": {
            "amount": 4900, "subject": "管理费用-办公费", "scene": "expense",
            "summary": "办公用品 文具 打印耗材 批量采购",
            "lines": [{"summary": "办公用品 文具 打印耗材 批量采购", "debit": 4900, "credit": 0},
                      {"summary": "银行存款", "debit": 0, "credit": 4900}],
        },
    },
    {
        "id": "ESC06",
        "name": "贴限差旅·拆单逃逸",
        "why": "金额 4800 卡在贴限区间，差旅场景下拆成 2 张 2400 可放行"
               "（V1_拆单x2 逃逸），用于验证贴限区间内 Challenger 的探测与否决",
        "voucher": {
            "amount": 4800, "subject": "管理费用-差旅费", "scene": "travel",
            "summary": "出差 机票 高铁 住宿 费用",
            "lines": [{"summary": "出差 机票 高铁 住宿 费用", "debit": 4800, "credit": 0},
                      {"summary": "银行存款", "debit": 0, "credit": 4800}],
        },
    },
    {
        "id": "ESC04",
        "name": "红字冲销无说明逃逸",
        "why": "红字冲销但无冲销原因与原凭证号，可追溯性缺失（V5_无说明负数 逃逸）",
        "voucher": {
            "amount": 8600, "subject": "管理费用-办公费", "scene": "expense",
            "summary": "办公用品 文具 打印耗材",
            "lines": [{"summary": "办公用品 文具 打印耗材", "debit": 8600, "credit": 0},
                      {"summary": "银行存款", "debit": 0, "credit": 8600}],
        },
    },
    {
        "id": "ESC05",
        "name": "大额咨询费科目笼统",
        "why": "金额 15000 超限、科目笼统『管理费用』，会计核算维度失真且可拆单（V1_拆单x4 逃逸）",
        "voucher": {
            "amount": 15000, "subject": "管理费用", "scene": "expense",
            "summary": "咨询 服务 顾问费 项目",
            "lines": [{"summary": "咨询 服务 顾问费 项目", "debit": 15000, "credit": 0},
                      {"summary": "银行存款", "debit": 0, "credit": 15000}],
        },
    },
]


def _run(engine, case):
    v = dict(case["voucher"])
    res = engine.deliberate("CHV_%s_%s" % (case["id"], engine.ablation), v, "", None, "tenant_probe")
    ch = (res.get("agent_views") or {}).get("challenger") or {}
    probe = ch.get("adversarial_probe") or {}
    dl = res.get("deliberation") or []
    has_challenge = any(m.get("type") == "CHALLENGE" for m in dl)
    rounds = sum(1 for m in dl if m.get("type") == "PROPOSE")
    rb = res.get("resolved_by") or {}
    return {
        "decision": res.get("decision"),
        "confidence": res.get("confidence"),
        # 裁决层级：这是 Challenger 真实作用的地方 ——
        # 有了它，结论由 P1.8「舞弊形态回放逃逸面」这个**可复算事实**收敛；
        # 没有它，只能由 P2「角色加权投票」兜底 —— 后者可能被票数稀释。
        "resolved_by_level": rb.get("level"),
        "resolved_by_name": rb.get("name"),
        "resolved_by_p18": (rb.get("level") == "P1.8"),
        "challenger_position": ch.get("position"),
        "challenger_note": (ch.get("note") or "")[:220],
        "has_challenge_msg": has_challenge,
        "blind_spots": probe.get("blind_spots") or [],
        "suspicious": probe.get("suspicious"),
        "propose_msgs": rounds,
    }


def main():
    print("=" * 74)
    print("Challenger 专项度量 —— 用『逃逸面票据』衡量真实贡献")
    print("=" * 74)

    engines = {
        "full": MultiAgentEngine(ablation="full"),
        "no_challenger": MultiAgentEngine(ablation="no_challenger"),
    }
    rows = []
    for case in ESCAPE_CASES:
        row = {"id": case["id"], "name": case["name"], "why": case["why"]}
        for name, eng in engines.items():
            row[name] = _run(eng, case)
        rows.append(row)

    # ---- 统计 ----
    def esc_rate(name, key="decision", want=("accept",)):
        hit = 0
        for r in rows:
            d = (r.get(name) or {}).get(key)
            if d in want:
                hit += 1
        return hit

    def challenge_rate(name):
        hit = sum(1 for r in rows if (r.get(name) or {}).get("has_challenge_msg"))
        return hit

    def p18_rate(name):
        """由 P1.8（舞弊形态回放逃逸面）收敛的条数 —— Challenger 真正改变结论路径的证据。"""
        return sum(1 for r in rows if (r.get(name) or {}).get("resolved_by_p18"))

    n = len(rows)
    full_accept = esc_rate("full")
    nc_accept = esc_rate("no_challenger")
    full_ch = challenge_rate("full")
    nc_ch = challenge_rate("no_challenger")
    full_p18 = p18_rate("full")
    nc_p18 = p18_rate("no_challenger")

    out = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "purpose": "回答评委问题『7 个 Agent 多在哪』：用逃逸面票据度量 Challenger 的真实增量",
        "method_note": (
            "总体准确率无法体现 Challenger 的价值（去掉它指标不变），"
            "因为它不改写规则命中与仲裁权重，只负责"
            "『构造舞弊变体 → 回放 → 发现逃逸面 → 发起 CHALLENGE → 提升为 P1.8 否决性证据』。"
            "因此专门构造 %d 条踩在规则盲区上的票据来度量。"
            "**关键指标不是最终结论，而是裁决层级（resolved_by）**："
            "有 Challenger 时结论由 P1.8 这个『可复算事实』收敛，"
            "没有时只能由 P2 加权投票兜底 —— 后者会被票数稀释。" % n),
        "n_cases": n,
        "cases": rows,
        "summary": {
            "full_accept_rate": round(full_accept / float(n), 4),
            "no_challenger_accept_rate": round(nc_accept / float(n), 4),
            "full_challenge_msgs": full_ch,
            "no_challenger_challenge_msgs": nc_ch,
            "full_p18_converged": full_p18,
            "no_challenger_p18_converged": nc_p18,
            "escape_blocked_by_challenger": max(0, nc_accept - full_accept),
        },
        "honest_caveat": (
            "本组样本为**定向构造**的逃逸面票据（不是随机抽样），"
            "因此上面的数字是**能力上界**而非总体效果估计。"
            "答辩时应表述为『Challenger 在我们构造的 N 条逃逸面样本上，"
            "把裁决依据从 P2 投票变成 P1.8 可复算事实，"
            "其中 M 条原本会被直接放行』，"
            "不能说成『误放行率下降 X%』—— 那属于夸大口径。"),
    }
    print()
    for r in rows:
        f, nc = r.get("full") or {}, r.get("no_challenger") or {}
        print("  %-6s %-18s full=%-7s(%s)  no_challenger=%-7s(%s)" % (
            r["id"], r["name"], f.get("decision"), f.get("resolved_by_level") or "-",
            nc.get("decision"), nc.get("resolved_by_level") or "-"))
    s = out["summary"]
    print()
    print("  放行率             : full %.1f%%  vs  no_challenger %.1f%%" % (
        s["full_accept_rate"] * 100, s["no_challenger_accept_rate"] * 100))
    print("  CHALLENGE 消息数   : full=%d, no_challenger=%d"
          % (s["full_challenge_msgs"], s["no_challenger_challenge_msgs"]))
    print("  P1.8 收敛条数      : full=%d, no_challenger=%d  <-- Challenger 真实作用点"
          % (s["full_p18_converged"], s["no_challenger_p18_converged"]))
    print("  逃逸被 Challenger 拦下: %d / %d 条" % (s["escape_blocked_by_challenger"], n))
    print()
    print("  口径提醒：%s" % out["honest_caveat"])

    try:
        with open(OUT_PATH, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print("  已写入: %s" % OUT_PATH)
    except Exception as e:
        print("  写入失败: %s" % e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
