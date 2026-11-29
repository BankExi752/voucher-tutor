# -*- coding: utf-8 -*-
"""v3.7.3 个人消费品类 / 红包零票据 规则回归（盲测第 4 批 43/43 放行、第 1 批 #2/#7 放行的修复）。

覆盖：
A. SEM-PERSONAL-CAT：品名属个人/家庭消费品类且记入费用科目 -> warn -> flag
B. SEM-PERSONAL-CAT 不误伤：库存商品进货、办公文具、普通零食、超市渠道名
C. SEM-REDPACKET：红包且摘要无事由 -> warn -> flag
D. SEM-REDPACKET 不误伤：摘要已写明团建/节日/员工等事由
E. 两条新命中均进 P1（SEM- 非 info 硬命中判据），不可被加权投票推翻
F. 历史 SEM-PERSONAL 行为不变（摘要自述词）

运行：python tests/test_personal_category_v373.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VT_REF_DATE", "2024-12-31")

from core import semantic as S          # noqa: E402
from core import rules as R             # noqa: E402
from core import arbitration as A       # noqa: E402
from core import eval as E              # noqa: E402

fails = []
total = 0


def check(name, cond, extra=""):
    global total
    total += 1
    print(("PASS  " if cond else "FAIL  ") + name + (("  " + str(extra)) if extra else ""))
    if not cond:
        fails.append(name)


def hits(summary, subject="管理费用-办公费", amount=100.0):
    v = {"summary": summary, "amount": amount, "subject": subject, "scene": "expense",
         "lines": [{"summary": summary, "debit": amount, "credit": 0, "subject": subject},
                   {"summary": "银行存款", "debit": 0, "credit": amount, "subject": "银行存款"}]}
    ctx = R.build_ctx(v)
    hs = R.RuleEngine().evaluate(ctx) + S.semantic_hits(v, ctx)
    return [h["rule_id"] for h in hs]


def verdict(summary, subject="管理费用-办公费", amount=100.0):
    v = {"summary": summary, "amount": amount, "subject": subject, "scene": "expense",
         "lines": [{"summary": summary, "debit": amount, "credit": 0, "subject": subject},
                   {"summary": "银行存款", "debit": 0, "credit": amount, "subject": "银行存款"}]}
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        return E._prod_hybrid(v)


# ---- A: 命中 ----
for s in ("婴儿纸尿裤 L码", "纸尿裤", "拉拉裤", "奶瓶奶嘴", "儿童零食", "护肤品", "面膜",
          "男装服装", "T恤", "衬衫", "健身卡", "养生壶", "奶粉", "婴幼儿湿巾"):
    check("A hit  %s" % s, "SEM-PERSONAL-CAT" in hits(s))
for s in ("婴儿纸尿裤", "服装 男装", "健身卡"):
    check("A flag %s" % s, verdict(s) == "flag", verdict(s))

# ---- B: 不误伤 ----
for s, sub in (("服装 批量进货 200件", "库存商品"), ("母婴用品批发", "库存商品"),
               ("购买打印纸与签字笔", "管理费用-办公费"), ("办公用品", "管理费用"),
               ("零食 茶歇", "管理费用-办公费"), ("心相连超市 商品采购", "管理费用-办公费"),
               ("牙膏", "管理费用-办公费"), ("香薰", "管理费用-办公费")):
    check("B no-hit  %s [%s]" % (s, sub), "SEM-PERSONAL-CAT" not in hits(s, sub))

# ---- B2: 工业语境豁免（v3.7.4）----
check("B2 no-hit 更换设备传动皮带", "SEM-PERSONAL-CAT" not in hits("更换设备传动皮带"))
check("B2 no-hit 设备皮带轮更换", "SEM-PERSONAL-CAT" not in hits("设备皮带轮更换"))
check("B2 hit 男士皮带（无工业语境）", "SEM-PERSONAL-CAT" in hits("男士皮带"))

# ---- C: 红包命中 ----
for s in ("微信群红包-发出群红包", "微信红包", "抢红包"):
    check("C hit  %s" % s, "SEM-REDPACKET" in hits(s))
check("C flag 群红包", verdict("微信群红包-发出群红包") == "flag")

# ---- D: 红包不误伤（有事由）----
for s in ("中秋团建 员工红包", "春节 员工红包", "年会抽奖红包", "客户节日红包"):
    check("D no-hit  %s" % s, "SEM-REDPACKET" not in hits(s))

# ---- E: 进 P1 硬层，不可被投票推翻 ----
check("E1 SEM-PERSONAL-CAT warn 进 P1",
      A._is_hard_hit(S._eval_hit("SEM-PERSONAL-CAT", "warn", 2.0, "x")))
check("E2 SEM-REDPACKET warn 进 P1",
      A._is_hard_hit(S._eval_hit("SEM-REDPACKET", "warn", 2.0, "x")))
check("E3 clause_id 映射到 CAS-OFF-002 / CAS-INV-001",
      S._SEM_CLAUSE.get("SEM-PERSONAL-CAT") == "CAS-OFF-002"
      and S._SEM_CLAUSE.get("SEM-REDPACKET") == "CAS-INV-001")

# ---- F: 历史 SEM-PERSONAL 不变 ----
check("F1 家庭聚餐 -> SEM-PERSONAL", "SEM-PERSONAL" in hits("家庭聚餐"))
check("F2 商务招待 无 SEM-PERSONAL", "SEM-PERSONAL" not in hits("客户商务招待"))
check("F3 商务招待 无 SEM-PERSONAL-CAT", "SEM-PERSONAL-CAT" not in hits("客户商务招待"))

print("\nFAIL=%d of %d" % (len(fails), total) if fails else "\nALL PASS (%d checks)" % total)
if fails:
    print("FAILED:", fails)
    sys.exit(1)
