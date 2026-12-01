# -*- coding: utf-8 -*-
"""真实电子发票品名抽取回归测试（v3.7.6）。

## 这条测试防什么

2026-12-01 第一次让系统直接读真实发票 PDF 时发现：8 张电子发票的品名
全部被抽成表格列头「单 位」，随后「税率/征收率」，导致：
  - 品名判空 → 个人消费品规则（SEM-PERSONAL-CAT）全部失效
  - 8 张票全部 accept，含两张会计明确判 reject 的（内衣、儿童洗澡架）

根因：电子发票的列头是**连续十几行**（项目名称/规格型号/单 位/数 量/…/备/注/开票人），
逐行比对 _COL_HEADER 挡不住带空格的「单 位」和不认识的「税率/征收率」，
于是一路滑到列头尾部当成品名。

修法：先认电子发票标准的「*类别*品名」行；退化路径则先跳过整段连续列头。

## 为什么用文本而不是 PDF 文件

测试要能在任何机器上跑，不依赖外部 PDF。这里用与真实发票**逐行一致**的文本
（从 26132… 那张内衣发票的实际 get_text() 结果抄下来），保证触发同一路径。

用法：python tests/test_invoice_item_extract.py
"""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.ocrguard import extract_item_name  # noqa: E402

# 真实电子发票的逐行文本（与 PDF get_text() 输出一致）
REAL_INVOICE = """电子发票（普通发票）
发票号码：
开票日期：
购
买
方
信
息
统一社会信用代码/纳税人识别号：
销
售
方
信
息
统一社会信用代码/纳税人识别号：
名称：
名称：
项目名称
规格型号
单 位
数 量
单 价
金 额
税率/征收率
税 额
合
计
价税合计（大写）
（小写）
备
注
开票人：
26132000003977733181
2026年11月30日
深圳市星瑞康医药科技有限公司
91440300MA5GA6GDXL
广宗县金色童年儿童玩具厂
91130531MA080980XD
¥177.23
¥1.77
壹佰柒拾玖圆整
¥179.00
张世欢
*玩具*儿童洗澡架
1%
台
177.23
1.77
177.227722772277
1
"""

# v3.7.7 起返回「税务分类*品名」——分类本身是判定依据
# （「*美容护肤品*奕沃好气色」里「美容护肤品」才是化妆品证据），不能丢。
CASES = [
    ("电子发票 · 表格列头连续",
     REAL_INVOICE, "玩具*儿童洗澡架"),
    ("电子发票 · 服装类",
     REAL_INVOICE.replace("*玩具*儿童洗澡架", "*服装*内衣"), "服装*内衣"),
    ("电子发票 · 鞋类",
     REAL_INVOICE.replace("*玩具*儿童洗澡架", "*鞋*拖鞋SLIPPER"), "鞋*拖鞋SLIPPER"),
    ("电子发票 · 纺织类",
     REAL_INVOICE.replace("*玩具*儿童洗澡架", "*纺织产品*小棉哚洗脸巾"), "纺织产品*小棉哚洗脸巾"),
    ("电子发票 · 印刷品",
     REAL_INVOICE.replace("*玩具*儿童洗澡架", "*印刷品*图书"), "印刷品*图书"),
    # v3.7.7：税务分类必须是返回的一部分，否则化妆品/罐头认不出来
    ("税务分类保留 · 化妆品",
     REAL_INVOICE.replace("*玩具*儿童洗澡架", "*美容护肤品*奕沃好气色"), "美容护肤品*奕沃好气色"),
    ("税务分类保留 · 食品",
     REAL_INVOICE.replace("*玩具*儿童洗澡架", "*罐头*本鲜匠正宗江西特"), "罐头*本鲜匠正宗江西特"),
]

# 这些串一旦被当作返回品名，说明又滑进了列头区
BAD_RETURNS = {"单 位", "单位", "税率/征收率", "规 格 型 号", "数 量", "单 价",
               "金 额", "税 额", "合", "计", "备", "注", "项目名称"}


def main():
    ok = 0
    total = 0
    for desc, text, expect in CASES:
        got = extract_item_name(text)
        total += 1
        bad = got in BAD_RETURNS
        hit = (got == expect)
        passed = hit and not bad
        ok += passed
        print("%s %-26s 期望 %-16s 实得 %-16s%s" % (
            "✅" if passed else "❌", desc, expect, repr(got),
            "  ← 又抽到列头了" if bad else ""))

    print()
    print("合计 %d 条，通过 %d 条" % (total, ok))
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
