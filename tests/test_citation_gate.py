# -*- coding: utf-8 -*-
"""准则引用校验的单元测试。

覆盖三类必须拦住的情况（这也是这个模块存在的理由）：
  1. 编号在库里但引用正文是编的；
  2. 编号本身不存在（模型/模板写错了一个不存在的条号）；
  3. 条目原文为空（知识库损坏时不能"假装校验通过"）。

以及一类必须放行的情况：真实原文（含标点/全半角差异）应当通过。
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from core import citation_gate as CG

PASS = FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS ", name)
    else:
        FAIL += 1
        print("FAIL ", name)


K = json.load(open(os.path.join(ROOT, "data", "knowledge.json"), encoding="utf-8"))
K = K if isinstance(K, list) else K.get("items", [])
IDX = CG.build_index(K)
SAMPLE = K[0]

# F1 原文片段（含省略号前缀差异，逐字子串）应通过
q = SAMPLE["content"][:24]
check("F1 原文片段通过", CG.verify_quote(SAMPLE["clause_id"], q, IDX)["ok"] is True)

# F2 标点/全角差异不应导致误判
q2 = q.replace("，", ",").replace("。", ".")
check("F2 标点半角差异仍通过", CG.verify_quote(SAMPLE["clause_id"], q2, IDX)["ok"] is True)

# F3 编造的正文必须被拦
r = CG.verify_quote(SAMPLE["clause_id"], "本条明确规定所有凭证必须由机器人自动通过", IDX)
check("F3 编造正文被拦", r["ok"] is False and "不逐字" in r["reason"])

# F4 不存在的编号必须被拦
r = CG.verify_quote("CAS-NOT-EXIST-999", "任意文字", IDX)
check("F4 假编号被拦", r["ok"] is False and "不存在" in r["reason"])

# F5 空编号
check("F5 空编号被拦", CG.verify_quote("", "x", IDX)["ok"] is False)

# F6 原文为空
check("F6 空原文被拦", CG.verify_quote("X", "x", {"X": {"clause_id": "X", "content": ""}})["ok"] is False)

# F7 批量过滤：一真两假
res = CG.filter_citations([
    {"clause_id": SAMPLE["clause_id"], "quote": q},
    {"clause_id": SAMPLE["clause_id"], "quote": "瞎写的"},
    {"clause_id": "NOPE", "quote": "x"},
], IDX)
check("F7 批量保留 1 丢弃 2", len(res["kept"]) == 1 and len(res["dropped"]) == 2 and not res["all_ok"])

# F8 整句闸：带引用且引用成立的句子保留
g = CG.gate([
    {"text": "借贷不平应拒识", "clause_id": SAMPLE["clause_id"], "quote": q},
    {"text": "另一句依据不实", "clause_id": SAMPLE["clause_id"], "quote": "编的"},
    {"text": "这句只是说明，没有引用"},
], IDX)
check("F8 闸保留 2 句、删除 1 句", len(g["kept_text"]) == 2 and len(g["removed"]) == 1)
check("F9 统计 pass_rate=0.5", g["stats"]["pass_rate"] == 0.5 and g["stats"]["cited"] == 2)

# F10 知识库整体可用：每条都能用自身原文通过自校验
bad = [e["clause_id"] for e in K
       if e.get("clause_id") and e.get("content")
       and not CG.verify_quote(e["clause_id"], e["content"], IDX)["ok"]]
check("F10 全部 %d 条知识自校验通过" % len(K), not bad)

print("\nPASS=%d FAIL=%d" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)
