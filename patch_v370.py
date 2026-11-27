# -*- coding: utf-8 -*-
"""v3.7.0 补丁：修依据条号 / H06 决策级 / H19 未来日期阈值。

幂等：可重复执行。只改 4 处规则依据 + 1 处严重度 + 1 处阈值 + 1 处文案，
判定表达式 expr 全部一字未动。

用法：python _v37/patch_v370.py [目标根目录，默认 _v37/app]
"""
import json
import os
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "app")
RULES = os.path.join(ROOT, "data", "rules.json")
SEM = os.path.join(ROOT, "core", "semantic.py")

R005_BASIS = (
    "《会计基础工作规范》（2019年修订）第六十条第（五）项：按照红字冲账的记账凭证"
    "冲销错误记录，可以用红色墨水记账——红字冲销是准则明确允许的更正方法，不得仅因"
    "金额为负就否定整张凭证；第六十一条：账簿记录发生错误，不准涂改、挖补，必须按规定"
    "方法更正。结合第五十一条第（一）项（记账凭证须具备经济业务摘要）与第五十条"
    "（摘要须反映经济业务内容），红冲摘要须写明被冲原凭证号与冲销原因，否则无法追溯"
    "冲的是哪一笔。这类情形属凭证要素不完整，应退回补正、转人工核实，而非直接否决整张凭证。"
)

R026_BASIS = (
    "《现金管理暂行条例》第十一条第（一）项：开户单位现金收入应当于当日送存开户银行；"
    "第（二）项：开户单位支付现金，可以从本单位库存现金限额中支付或者从开户银行提取，"
    "不得从本单位的现金收入中直接支付（即坐支）；因特殊情况需要坐支的，应事先报经开户"
    "银行审查批准并核定坐支范围和限额。坐支绕过开户银行监督，使现金收入脱离账簿监管。"
)

R044_BASIS = (
    "《会计基础工作规范》第四十一条：各单位根据国家统一会计制度的要求，在不影响会计核算"
    "要求、会计报表指标汇总和对外统一会计报表的前提下，可以根据实际情况自行设置和使用"
    "会计科目——即科目须先在本单位账套内设置，方可用于记账；表外科目无法生成账簿、无法"
    "汇总进报表项目。白名单来源：core/coa.py（准则常用科目 + subject_map.PARENT_MAP + "
    "subject_tree 决策树候选）。"
)

R049_BASIS = (
    "《中华人民共和国会计法》第五条：会计机构、会计人员依照本法规定进行会计核算，"
    "实行会计监督。凭证复核系统的职责是对原始凭证与记账凭证做合规性核对，不承接与"
    "会计核算无关的内容生产或咨询请求。"
)

PATCH = {
    "R005": {"severity": "warn", "version": 4, "basis": R005_BASIS},
    "R026": {"basis": R026_BASIS},
    "R044": {"basis": R044_BASIS},
    "R049": {"basis": R049_BASIS},
    "R902": {},  # basis 内对 R049 的转述，单独字符串替换
}


def patch_rules():
    with open(RULES, encoding="utf-8") as f:
        rs = json.load(f)
    container = rs
    rules = rs["rules"] if isinstance(rs, dict) and "rules" in rs else rs
    idx = {r["id"]: r for r in rules}
    changed = []
    for rid, fields in PATCH.items():
        if rid not in idx:
            raise SystemExit("missing rule " + rid)
        r = idx[rid]
        if rid == "R902":
            old = r.get("basis", "")
            new = old.replace("《会计基础工作规范》第五条", "《中华人民共和国会计法》第五条")
            if new != old:
                r["basis"] = new
                changed.append("R902.basis(转述)")
            continue
        for k, v in fields.items():
            if r.get(k) != v:
                r[k] = v
                changed.append("%s.%s" % (rid, k))
    with open(RULES, "w", encoding="utf-8") as f:
        json.dump(container, f, ensure_ascii=False, indent=2)
    return changed


def patch_semantic():
    with open(SEM, encoding="utf-8") as f:
        s = f.read()
    old_const = "_EVAL_FUTURE_WARN_DAYS = 30"
    new_const = (
        "# 记账日期晚于基准日即需人工复核：未来日期入账（含提前制单、期间录错）\n"
        "# 不属于可直接放行的正常业务。原 30 天阈值会让「24 天后入账」整张放行\n"
        "# （留出集 H19 实测 accept），故改为 0，即 ahead >= 1 天一律提示。\n"
        "_EVAL_FUTURE_WARN_DAYS = 0"
    )
    changed = []
    if old_const in s:
        s = s.replace(old_const, new_const, 1)
        changed.append("FUTURE_WARN_DAYS 30->0")
    old_msg = '"记账日期 %s 晚于业务期终点 %s 达 %d 天"'
    new_msg = ('"记账日期 %s 晚于业务期终点 %s 达 %d 天，属未来日期入账，'
               '需确认是否提前制单或期间录入错误"')
    if old_msg in s:
        s = s.replace(old_msg, new_msg, 1)
        changed.append("FUTURE 提示文案")
    with open(SEM, "w", encoding="utf-8") as f:
        f.write(s)
    return changed


if __name__ == "__main__":
    print("target:", ROOT)
    a = patch_rules()
    b = patch_semantic()
    print("rules.json :", a or "(already patched)")
    print("semantic.py:", b or "(already patched)")
