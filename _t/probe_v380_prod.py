# -*- coding: utf-8 -*-
"""线上自证 v3.8.0：用生产代码与数据跑判定，不写任何存储。"""
import os
import sys

ROOT = "/opt/vouchertutor-v3"
sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.setdefault("VT_REF_DATE", "2024-12-31")

from core.eval import _prod_hybrid
from core.semantic import semantic_hits, _EVAL_PERSONAL_CATEGORIES

print("个人消费品类表：", [(c, len(k)) for c, k in _EVAL_PERSONAL_CATEGORIES])
print()

CASES = [
    ("乳制品*伊利脱脂纯牛奶", "管理费用-职工福利费", "flag", "乳制品未收录时的漏判"),
    ("方便食品*满小饱米线", "管理费用-职工福利费", "flag", "方便食品"),
    ("调味品*有机核桃酱油", "管理费用-职工福利费", "flag", "家庭食品"),
    ("调味品*有机核桃酱油", "管理费用-业务招待费", "flag", "招待用的调料"),
    ("焙烤食品*烘焙燕麦片", "管理费用-职工福利费", "flag", "焙烤食品"),
    ("口腔清洁护理品*美白牙膏", "管理费用-职工福利费", "flag", "牙膏记福利费"),
    ("印刷品*图书", "管理费用-职工教育经费", "accept", "无童书线索(无seller)"),
    ("印刷品*会计学原理", "管理费用-职工教育经费", "accept", "专业书不误伤"),
    ("食堂采购酱油", "管理费用-职工福利费", "accept", "食堂语境豁免"),
    ("员工工装定制", "管理费用-劳动保护费", "accept", "工装不误伤"),
    ("日用杂品*中性笔", "管理费用-办公费", "accept", "办公耗材"),
    ("更换设备传动皮带", "管理费用-办公费", "accept", "工业豁免"),
]

ok = 0
for item, sub, want, note in CASES:
    v = {"summary": item, "amount": 100, "subject": sub, "scene": "expense",
         "lines": [{"summary": item, "debit": 100, "credit": 0, "subject": sub},
                   {"summary": "银行存款", "debit": 0, "credit": 100, "subject": "银行存款"}]}
    got = _prod_hybrid(v)
    flag = "PASS" if got == want else "FAIL"
    ok += got == want
    sem = [h.get("rule_id") for h in semantic_hits(v, {}) if str(h.get("rule_id")).startswith("SEM")]
    print("%s %-28s %-16s -> %-6s (期望 %-6s) %s" % (flag, item, sub[:14], got, want, sem))
print()
print("结果 %d/%d" % (ok, len(CASES)))
