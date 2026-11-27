# -*- coding: utf-8 -*-
"""R048「摘要可核查性」回归测试（v3.7.2 判据收窄后）。

背景（自审发现，2026-11-06）：
  原判据为 `_sm in _VAGUE_EXACT or len(_sm) <= 3`。`len <= 3` 把中文凭证
  里**完全正常**的摘要一律判为空泛——中文摘要本就常为 2-4 字（"机票""住宿费"
  "物业费""火车票""手续费"）。实测 240 题评测集中，20 条合规票的误报
  **全部**由该长度启发式触发，FPR 由 0.017 恶化到 0.333。
  同时 `_VAGUE_EXACT` 把「办公用品」「差旅费」「会议费」等**费用类别名**
  也当作空泛，属过宽。

修复后的判据（只保留「说了等于没说」）：
  ① 内容空洞词：不指向任何具体经济事项（费用/报销/支出/杂费/其他/…）
  ② 模糊后缀：一批 / 若干 / 等 / 及其他 / 杂项 / 之类

本测试锁死两侧边界：
  A. 真正空泛的摘要必须仍被 R048 抓住（防修复过度、规则失效）
  B. 中文正常摘要必须不再被误报（防回退到长度启发式）
  C. 生产链路 build_ctx 的摘要回退（分录摘要 -> 凭证摘要）必须生效，
     否则 R048 在评测链路中会静默失效
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from core import rules as R

FAILED = []


def check(name, got, want):
    ok = (got == want) if not callable(want) else want(got)
    print("%-4s %-56s got=%s" % ("PASS" if ok else "FAIL", name, got))
    if not ok:
        FAILED.append(name)


def _voucher(summary):
    """构造一张摘要为 summary 的干净凭证（借贷平、科目明确、无其他缺陷）。"""
    return {
        "amount": 1000,
        "subject": "管理费用",
        "scene": "expense",
        "summary": summary,
        "lines": [
            {"summary": summary, "debit": 1000, "credit": 0},
            {"summary": "银行存款", "debit": 0, "credit": 1000},
        ],
    }


def _r048(summary):
    ctx = R.build_ctx(_voucher(summary))
    return "R048" in [h.get("rule_id") for h in R.RuleEngine().evaluate(ctx)]


print("=" * 78)
print("A. 真正空泛的摘要 —— 必须仍被抓住（规则不得失效）")
print("-" * 78)
for sm in ["费用", "报销", "支出", "杂费", "其他", "业务费", "办公费",
           "采购", "材料", "货款", "招待费", "业务招待费"]:
    check("空洞词 %s -> 判空泛" % sm, _r048(sm), True)

for sm in ["办公用品一批", "耗材若干", "零星支出等", "杂项之类"]:
    check("模糊后缀 %s -> 判空泛" % sm, _r048(sm), True)

print()
print("B. 中文正常摘要 —— 不得再误报（防回退到长度启发式）")
print("-" * 78)
for sm in ["机票", "住宿费", "物业费", "火车票", "手续费", "打印", "文具",
           "用品", "打车", "茶歇", "办公用品", "差旅费", "会议费", "培训费",
           "咨询费", "服务费", "运费", "快递费", "维修", "劳保", "通讯费",
           "印刷费", "书报费", "商务餐", "用车费"]:
    check("正常摘要 %s -> 不判空泛" % sm, _r048(sm), False)

check("详细摘要 购买A4纸两箱给行政部 -> 不判空泛",
      _r048("购买A4纸两箱给行政部"), False)

print()
print("C. 摘要回退口径 —— 生产链路与评测链路必须一致")
print("-" * 78)
_v = {"amount": 1000, "subject": "管理费用", "scene": "expense",
      "lines": [{"summary": "办公用品", "debit": 1000, "credit": 0},
                {"summary": "银行存款", "debit": 0, "credit": 1000}]}
check("凭证无 summary 时，build_ctx 回退取首条分录摘要",
      R.build_ctx(_v).get("summary"), "办公用品")

# 评测链路 _ctx 必须与生产同源，否则摘要类规则在评测中静默失效
from core import eval as ev  # noqa: E402

check("eval._ctx 与 rules.build_ctx 摘要口径一致",
      ev._ctx(_v).get("summary"), R.build_ctx(_v).get("summary"))

print()
print("=" * 78)
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), FAILED))
    sys.exit(1)
print("ALL PASS")
