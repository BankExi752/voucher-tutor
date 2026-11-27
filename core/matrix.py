"""
core/matrix.py —— 业务场景 × 规则覆盖矩阵（承认覆盖边界，不是"万能"声明）。

设计动机：财务系统最容易被质疑的是"你这套规则覆盖了什么、没覆盖什么、没覆盖的怎么办"。
与其在 PPT 上写"覆盖全部业务"，不如把矩阵摆出来：每个场景对应哪些科目、
哪些规则编号真实存在（不是空号）、这部分业务遇到过多少次、
以及**规则盖不住的时候走什么兜底策略**。

矩阵每一行都从 data/rules.json 实时统计：
  - rule_ids      该场景真实存在的规则编号（空号会显示为缺口，不粉饰）
  - missing       编号区间里尚未成文的规则（诚实暴露空白）
  - hit_count     该行规则在真实复核中的累计命中次数（取自 rulestats）
"""
import json
import os

import config
from core import rules as rules_mod
from core import rulestats

RULES_PATH = os.path.join(config.DATA_DIR, "rules.json")

# 场景定义：编号区间、主责科目、未覆盖时的兜底策略
SCENES = [
    {
        "scene": "费用报销",
        "scene_key": "expense",
        "desc": "差旅、交通、办公、通讯、招待等日常支出类凭证",
        "subjects": ["管理费用", "管理费用-差旅费", "管理费用-业务招待费",
                     "销售费用", "交通费", "会议费", "职工教育经费"],
        "rules_from": "R001", "rules_to": "R012",
        "fallback": "低置信 → 转人工",
        "fallback_detail": "规则未覆盖且 Ar 置信度低于拒识阈值时不做猜测："
                           "挂黄条（flag）并转人工复核，同时用检索增强返回最相近的准则条款供会计参考。",
    },
    {
        "scene": "薪酬与内部管控",
        "scene_key": "control",
        "desc": "工资总额、房租预算、会议费、培训费、交通费、往来款等内部管控类凭证",
        "subjects": ["应付职工薪酬", "管理费用-租赁费", "会议费", "职工教育经费", "交通费", "其他应收款"],
        "rules_from": "R013", "rules_to": "R019",
        "fallback": "预算基线校验",
        "fallback_detail": "该区间为企业内部管控阈值（baseline），非国家法定标准：超限触发后由预算与制度基线判定，"
                           "语义存疑时转人工并给出最相近的内部制度或准则条款。",
    },
    {
        "scene": "采购与付款",
        "scene_key": "purchase",
        "desc": "原材料/库存商品采购、固定资产购置、应付账款结算",
        "subjects": ["原材料", "库存商品", "固定资产", "应付账款",
                     "应交税费-应交增值税（进项税额）"],
        "rules_from": "R020", "rules_to": "R021",
        "fallback": "模型轻量校验",
        "fallback_detail": "三单（订单/验收/发票）要素是否齐全、金额勾稽是否成立由规则判定；"
                           "仅当要素完整但语义存疑（如规格描述不一致）时才调用轻量模型做交叉校验。",
    },
    {
        "scene": "银行收付",
        "scene_key": "bank",
        "desc": "银行存款收支、跨行汇款、账户手续费、现金存取",
        "subjects": ["银行存款", "库存现金", "其他货币资金", "财务费用-手续费"],
        "rules_from": "R022", "rules_to": "R030",
        "fallback": "双边自动核对",
        "fallback_detail": "银行流水与账面日记账逐笔做双边勾兑（金额+日期+对手方），"
                           "勾兑不上的自动生成余额调节表，未达账项禁止单边确认入账。",
    },
]


def _load_rules():
    try:
        with open(RULES_PATH, encoding="utf-8") as f:
            rs = json.load(f)
        return {r["id"]: r for r in rs if isinstance(r, dict)}
    except Exception:
        return {}


def _range_ids(frm, to):
    """生成编号区间（用于检查哪些编号还没有规则）。"""
    out = []
    n1 = int(frm[1:])
    n2 = int(to[1:])
    for i in range(n1, n2 + 1):
        out.append("R%03d" % i)
    return out


def build():
    """组装完整矩阵：前三行为业务场景，最后一行收拢其余规则（通用/工资/税务/跨期等）。"""
    all_rules = _load_rules()
    snap = rulestats.STATS.snapshot()
    hitmap = snap.get("rules") or {}
    counted = set()

    rows = []
    for sc in SCENES:
        want = _range_ids(sc["rules_from"], sc["rules_to"])
        present = [rid for rid in want if rid in all_rules]
        missing = [rid for rid in want if rid not in all_rules]
        counted.update(present)
        hits = sum(int((hitmap.get(rid) or {}).get("hits", 0)) for rid in present)
        rows.append({
            "scene": sc["scene"], "scene_key": sc["scene_key"], "desc": sc["desc"],
            "subjects": sc["subjects"],
            "rules_range": "%s-%s" % (sc["rules_from"], sc["rules_to"]),
            "rule_ids": present, "missing_ids": missing,
            "rule_count": len(present),
            "hit_count": hits,
            "fallback": sc["fallback"], "fallback_detail": sc["fallback_detail"],
        })

    rest = sorted([rid for rid in all_rules if rid not in counted])
    hits = sum(int((hitmap.get(rid) or {}).get("hits", 0)) for rid in rest)
    rows.append({
        "scene": "通用规则与跨场景", "scene_key": "common",
        "desc": "工资薪酬、房租、待摊费用、发票合规、报销时限、审批权限等跨场景控制点",
        "subjects": ["应付职工薪酬", "管理费用-租赁费", "其他应收款", "全部科目"],
        "rules_range": "R031 及以上",
        "rule_ids": rest, "missing_ids": [],
        "rule_count": len(rest), "hit_count": hits,
        "fallback": "检索增强 + 转人工",
        "fallback_detail": "先由准则库检索 Top-N 条款给出依据，规则未命中且检索证据不足时转人工；"
                           "记忆层记下该类形态，累积到一定支持度后建议沉淀为新规则。",
    })

    return {
        "rows": rows,
        "total_rules": len(all_rules),
        "covered_rules": len(counted),
        "total_hits": int(snap.get("total_hits", 0)),
        "updated_at": snap.get("updated_at"),
        "note": "矩阵中的规则编号、条目数与命中次数均实时取自 data/rules.json 与 "
                "data/rule_hits.json，编号区间内尚缺的规则会在「缺口」列明确列出。",
    }


if __name__ == "__main__":
    print(json.dumps(build(), ensure_ascii=False, indent=1)[:1200])
