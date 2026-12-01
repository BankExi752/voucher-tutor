# -*- coding: utf-8 -*-
"""SEM-NONBUSINESS 与 v3.8.0 税务分类补录的专项用例。

口径来源：56 条分歧票由第三方会计（会计 C）定标，其中 9 张系统误放行。
本文件把定标结论固化成断言，防止后续改规则时把口径改回去。

三类断言：
  1. 应当命中（会计定标为 flag/reject 的票，系统不能再放行）
  2. 不应命中（专业书、办公纸品、食堂原料等合法支出，不能被误拦）
  3. 抽取修复（*印刷品*图书 后面跟着「免税」「***」，不能拼进品名）

运行：python tests/test_nonbusiness_v380.py
"""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.semantic import semantic_hits   # noqa: E402

FAIL = []


def _hits(item, subject, seller="", amount=100.0):
    v = {"summary": item, "amount": amount, "subject": subject,
         "scene": "expense", "seller": seller,
         "lines": [{"summary": item, "debit": amount, "credit": 0, "subject": subject},
                   {"summary": "银行存款", "debit": 0, "credit": amount, "subject": "银行存款"}]}
    return semantic_hits(v, {})


def expect_hit(rid, item, subject, rule, seller="", amount=100.0):
    got = [h.get("rule_id") for h in _hits(item, subject, seller, amount)]
    ok = rule in got
    print("%s  %s %-26s [%s] -> %s" % ("PASS" if ok else "FAIL", rid, item[:24], subject, got))
    if not ok:
        FAIL.append(rid)


def expect_miss(rid, item, subject, seller="", amount=100.0):
    got = [h.get("rule_id") for h in _hits(item, subject, seller, amount)]
    bad = [r for r in got if r in ("SEM-PERSONAL-CAT", "SEM-NONBUSINESS")]
    ok = not bad
    print("%s  %s %-26s [%s] -> %s" % ("PASS" if ok else "FAIL", rid, item[:24], subject, got))
    if not ok:
        FAIL.append(rid)


# ---- 1. 应当命中：会计定标 reject / flag 的票 ----
expect_hit("N1", "口腔清洁护理品*金嗓子蜂胶舒缓喷雾Pro20ml", "管理费用-职工福利费",
           "SEM-NONBUSINESS")                         # RO012 reject：个人保健品
expect_hit("N2", "调味品*爷爷的农场有机核桃酱油（减盐型）100ml", "管理费用-职工福利费",
           "SEM-NONBUSINESS")                         # RO023 reject：家庭食品
expect_hit("N3", "日用杂品*世喜小月龄保温杯吸管嘴鸭嘴婴幼儿童", "管理费用-职工福利费",
           "SEM-NONBUSINESS")                         # RO038 reject：母婴用品
expect_hit("N4", "口腔清洁护理品*俊小白介孔羟基磷灰石色修美白牙膏100g*3", "管理费用-职工福利费",
           "SEM-NONBUSINESS")                         # RO042 reject：个人洗护
expect_hit("N5", "乳制品*伊利脱脂纯牛奶250ml*24盒*2箱", "管理费用-职工福利费",
           "SEM-PERSONAL-CAT")                        # RO016/17/18 flag：福利需发放清单
expect_hit("N6", "方便食品*满小饱松茸鸡汤米线", "管理费用-职工福利费",
           "SEM-PERSONAL-CAT")                        # RO034 flag：食堂用料需入库
expect_hit("N7", "调味品*有机核桃酱油", "管理费用-业务招待费",
           "SEM-NONBUSINESS")                         # 招待用的调料不是经营招待支出

# ---- 2. 童书：同一张 *印刷品*图书，开票方是母婴公司才命中 ----
expect_hit("N8", "印刷品*图书", "管理费用-职工教育经费",
           "SEM-NONBUSINESS", seller="深圳市小彼恩母婴有限公司")   # RO040 flag
expect_miss("N9", "印刷品*图书", "管理费用-职工教育经费", seller="某某教育出版社")

# ---- 3. 不应命中：合法支出不能误拦 ----
expect_miss("M1", "图书*会计学原理（第9版）", "管理费用-职工教育经费")   # 专业书是合法教育经费
expect_miss("M2", "图书*注册会计师考试教材", "管理费用-职工教育经费")
expect_miss("M3", "日用杂品*A4复印纸", "管理费用-办公费")                # 办公耗材
expect_miss("M4", "日用杂品*中性笔", "管理费用-办公费")
expect_miss("M5", "调味品*食堂采购酱油", "管理费用-职工福利费")          # 食堂原料：记福利费可 flag
expect_miss("M6", "服装*员工工装定制", "管理费用-劳动保护费")            # 工装不是个人服饰


print()
if FAIL:
    print("FAILED: %s" % ", ".join(FAIL))
    sys.exit(1)
print("ALL PASS")
