# -*- coding: utf-8 -*-
"""为 R152–R155 生成专项验收用例，跑一遍并输出结果。

为什么单独做这一批：规则从 77 条涨到 81 条，但评测集（240 主集 / 500 扩展集）
里几乎没有这 4 条规则覆盖的场景——规则增加了、验证没增加，这是评审最容易追问的点。

设计原则：
  每条规则至少给 2 正例（该命中）和 2 反例（不该命中），
  用来同时测「漏报」和「误报」两个方向，而不是只测能命中。

诚实边界：
  · 本批是**按规则关键词构造**的，不是真实票据，只能验证规则的判定逻辑是否正确；
  · 它能回答「这 4 条规则是否按设计生效」，不能回答「换一批真实票据准确率多少」；
  · 后者需要外部票据 + 人工标注，本文件不冒充那个结论。

用法：python tools/r152_155_cases.py
"""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import rules as rules_mod  # noqa: E402

# (规则, 预期是否命中, 摘要, 科目, 金额, 说明)
CASES = [
    # ---- R152 跨年度费用未说明 ----
    ("R152", True,  "上年 12 月差旅费报销", "管理费用-差旅费", 2400,  "含「上年」且无说明"),
    ("R152", True,  "去年发生的会议费",     "管理费用-会议费", 5600,  "含「去年」且无说明"),
    ("R152", True,  "跨年度技术服务费",     "管理费用",       88000, "含「跨年」且无说明"),
    ("R152", False, "上年 12 月差旅费报销 经批准跨期", "管理费用-差旅费", 2400, "含「经批准」，不应命中"),
    ("R152", False, "本月差旅费报销",       "管理费用-差旅费", 1200, "无跨年关键词，不应命中"),

    # ---- R153 代垫款记入费用科目 ----
    ("R153", True,  "代垫员工张三出差机票", "管理费用-差旅费", 1800, "代垫 + 费用科目 + 金额>1000"),
    ("R153", True,  "垫付客户招待费",       "销售费用-业务招待费", 3000, "垫付 + 销售费用"),
    ("R153", False, "代垫员工张三出差机票", "其他应收款-员工", 1800, "记其他应收款属正确做法，不应命中"),
    ("R153", False, "代垫员工快递费",       "管理费用-办公费", 200,  "金额未超 1000，不应命中"),

    # ---- R154 押金保证金记入费用科目 ----
    ("R154", True,  "租房押金 办公场地",    "管理费用-租赁费", 20000, "押金 + 费用科目"),
    ("R154", True,  "投标保证金 某项目",    "营业费用",        50000, "保证金 + 营业费用"),
    ("R154", False, "租房押金 办公场地",    "其他应收款",      20000, "记其他应收款属正确做法，不应命中"),
    ("R154", False, "租房租金 办公场地",    "管理费用-租赁费", 20000, "是租金不是押金，不应命中"),

    # ---- R155 预付款缺合同依据 ----
    ("R155", True,  "预付供应商货款",       "预付账款", 60000,  "预付账款 + 无合同号"),
    ("R155", True,  "预付某供应商工程款",   "预付账款", 500000, "预付账款 + 无合同号"),
    ("R155", False, "预付某供应商货款 合同号 HT2026001", "预付账款", 60000, "有合同号，不应命中"),
    ("R155", False, "预付某供应商货款 已签协议", "预付账款", 60000, "有协议依据，不应命中"),
    ("R155", False, "预付供应商货款",       "管理费用", 60000,  "未走预付账款科目，不在本条范围"),

    # ---- R156 服务类支出缺合同/验收 ----
    ("R156", True,  "技术服务费",           "管理费用", 4900,   "服务类 + 无合同无验收 + 金额达标"),
    ("R156", True,  "管理咨询服务费",       "管理费用-服务费", 4990, "服务类 + 无依据"),
    ("R156", False, "技术服务费 合同 HT2026001", "管理费用", 4900, "有合同号，不应命中"),
    ("R156", False, "技术服务费 已验收",    "管理费用", 4900,  "有验收记录，不应命中"),
    ("R156", False, "技术服务费",           "管理费用", 1500,  "金额未达 2000 门槛，不应命中"),
    ("R156", False, "网络服务费",           "管理费用", 2900,  "非技术/咨询/设计类，不在本条范围"),
]


def build_voucher(summary, subject, amount):
    """构造最小凭证上下文：借贷平衡的两行分录。"""
    return {
        "summary": summary,
        "amount": amount,
        "subject": subject,
        "lines": [
            {"summary": summary, "debit": amount, "credit": 0, "subject": subject},
            {"summary": "银行存款", "debit": 0, "credit": amount, "subject": "银行存款"},
        ],
    }


def main():
    engine = rules_mod.RuleEngine()
    all_rules = engine.rules
    if isinstance(all_rules, dict):
        all_rules = all_rules.get("rules", [])
    by_id = {r["id"]: r for r in all_rules}
    missing = [r for r in ("R152", "R153", "R154", "R155", "R156") if r not in by_id]
    if missing:
        raise SystemExit("规则库缺少：%s" % missing)

    rows, ok_n = [], 0
    for rid, expect_hit, summary, subject, amount, note in CASES:
        v = build_voucher(summary, subject, amount)
        hits = engine.evaluate(rules_mod.build_ctx(v))
        hit_ids = {h.get("rule_id") or h.get("id") for h in (hits or [])}
        got = rid in hit_ids
        ok = got == expect_hit
        ok_n += ok
        rows.append({
            "规则": rid, "预期": "命中" if expect_hit else "不命中",
            "实际": "命中" if got else "不命中", "结论": "PASS" if ok else "FAIL",
            "摘要": summary, "科目": subject, "金额": amount, "说明": note,
        })
        print("  %s %-5s %-22s 预期%s 实际%s" % (
            "✅" if ok else "❌", rid, summary[:20], rows[-1]["预期"], rows[-1]["实际"]))

    print()
    print("合计 %d 条，通过 %d 条，失败 %d 条" % (len(rows), ok_n, len(rows) - ok_n))

    out = os.path.join(ROOT, "docs", "R152-R156专项用例.csv")
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        import csv
        w = csv.DictWriter(f, fieldnames=["规则", "预期", "实际", "结论", "摘要", "科目", "金额", "说明"])
        w.writeheader()
        w.writerows(rows)
    print("已写入", os.path.relpath(out, ROOT))
    return 0 if ok_n == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
