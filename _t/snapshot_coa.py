# -*- coding: utf-8 -*-
"""科目判定快照（只读）：部署前后各跑一次，diff 必须为空。

为什么必须在覆盖代码**之前**跑
------------------------------
新版 core/coa.py 把白名单从「硬编码」改成「配置驱动（data/coa/*.json）」。
这类改造最容易出的问题不是崩，而是**判定悄悄变宽或变紧**：
  · 变宽 → "管理费用-火星费" 混过去（安全回退）；
  · 变紧 → 真实科目被判非法（复核者骂人，业务不可落地）。
两者都不会报错，只会在几天后被人发现。所以先在旧代码上把判定定格，
部署后用新代码再跑一遍同一份清单，逐条 diff。

快照内容
--------
1) 白名单规模与内容摘要（多个可能的变量名，改造前后命名不同）；
2) 一份固定的判定清单：评测集科目 + 常见三级 + 已知臆造词 + alias 写法，
   逐条记录 is_known / detail 的 known、canonical。

用法：python3 snapshot_coa.py <ROOT> <OUT.json> [profile]
只读，不写 data/。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
OUT = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "_t", "coa_snapshot.json")
PROFILE = sys.argv[3] if len(sys.argv) > 3 else ""
sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.setdefault("VT_REF_DATE", "2024-12-31")

# 固定清单：不随账套文件变化，保证部署前后可逐条比
PROBES = [
    # 评测集出现过的 23 个科目
    "管理费用-办公费", "管理费用-差旅费", "管理费用-业务招待费", "管理费用-会议费",
    "管理费用-水电费", "管理费用-通讯费", "管理费用-租赁费", "管理费用-职工福利费",
    "管理费用-社会保险费", "管理费用-住房公积金", "管理费用-折旧费", "管理费用-摊销费",
    "管理费用-咨询费", "管理费用-诉讼费", "管理费用-聘请中介机构费", "管理费用-车辆使用费",
    "管理费用-研究费用", "管理费用-技术转让费", "管理费用-董事会费", "管理费用-培训费",
    "管理费用-修理费", "管理费用-其他", "管理费用-服务费", "管理费用-检测费",
    "管理费用-装修费", "管理费用-维修费",
    # 三级与自由层级
    "管理费用-办公费-打印纸", "管理费用-差旅费-住宿", "管理费用-差旅费-市内交通",
    "管理费用-业务招待费-客户餐费", "管理费用-职工薪酬-社保", "管理费用-职工薪酬-工资",
    "银行存款-工商银行-基本户", "银行存款-招商银行-一般户", "应交税费-应交增值税-进项税额",
    "应交税费-应交增值税-销项税额", "应交税费-应交增值税-进项税额转出",
    "应付职工薪酬-工资", "固定资产-电子设备-笔记本电脑", "其他应收款-备用金-行政部",
    "主营业务收入-商品销售", "库存商品-办公用品", "原材料-钢材", "应收账款-客户A",
    "预付账款-房租", "销售费用-广告宣传费", "销售费用-运输费", "销售费用-职工薪酬",
    "财务费用-手续费", "财务费用-利息支出", "财务费用-汇兑损益", "财务费用-现金折扣",
    # 臆造（必须全 False）
    "火星费用-星际差旅", "管理费用-火星费", "管理费用-星际旅费", "销售费用-火箭燃料",
    "研发费用-占卜费", "财务费用-香火钱", "主营业务收入-空气", "银行存款-月球分行",
    "应交税费-火星税", "固定资产-飞碟", "应付职工薪酬-星际补贴", "管理费用-加班零食费",
    "销售费用-客户陪玩费", "制造费用-许愿池", "其他应收款-外星人", "长期待摊费用-时空隧道",
    "无形资产-永动机专利", "营业外支出-宇宙射线", "管理费用-办公费-火星文具",
    "销售费用-广告宣传费-月球投放", "库存现金-平行宇宙", "预付账款-时间机器",
    "研发支出-长生不老", "税金及附加-银河税",
    # 一级科目
    "管理费用", "销售费用", "财务费用", "银行存款", "库存现金", "应交税费",
    "应付职工薪酬", "固定资产", "主营业务收入", "主营业务成本", "原材料", "库存商品",
]


def source_fingerprint(mod):
    """白名单内容指纹：改造前后变量名可能不同，逐个试。"""
    for nm in ("_SOURCES", "_SUBJECTS", "SUBJECTS", "_WHITELIST", "_NAMES"):
        v = getattr(mod, nm, None)
        if v is None:
            continue
        if isinstance(v, dict):
            items = sorted(v.keys())
        elif isinstance(v, (set, list, tuple)):
            items = sorted(str(x) for x in v)
        else:
            continue
        raw = "\n".join(items).encode("utf-8")
        return {"var": nm, "n": len(items), "sha256": hashlib.sha256(raw).hexdigest()}
    return {"var": None, "n": 0, "sha256": None}


def main():
    from core import coa

    if PROFILE:
        try:
            reload_info = coa.reload(PROFILE)
        except Exception as exc:
            reload_info = {"reload_error": repr(exc)}
    else:
        reload_info = {}

    snap = {
        "root": ROOT,
        "profile_arg": PROFILE,
        "reload": reload_info,
        "load_error": getattr(coa, "LOAD_ERROR", None),
        "sources": source_fingerprint(coa),
        "probes": {},
    }
    for s in PROBES:
        rec = {"known": bool(coa.is_known(s))}
        try:
            d = coa.detail(s)
            rec["canonical"] = d.get("canonical", "")
            rec["aliased"] = bool(d.get("aliased"))
            rec["nonsense_hit"] = d.get("nonsense_hit", "")
        except Exception as exc:
            rec["detail_error"] = repr(exc)
        snap["probes"][s] = rec

    with io.open(OUT, "w", encoding="utf-8", newline="\n") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    print("快照写入 %s" % OUT)
    print("  sources: %r" % (snap["sources"],))
    print("  load_error: %r" % (snap["load_error"],))
    print("  known=True: %d / %d"
          % (sum(1 for v in snap["probes"].values() if v["known"]), len(snap["probes"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
