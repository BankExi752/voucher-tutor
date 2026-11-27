# -*- coding: utf-8 -*-
"""VoucherTutor 科目推荐回归测试（手写《收款收据》修复后）。

覆盖：
  A. 金额抽取：日期碎片 / 小写金额栏 / 单价栏 / 增值税发票
  B. 大写金额解析：表头单位词不算金额；真实大写必须能解析
  C. 交叉校验：不因票面表头产生假冲突
  D. 科目推荐：贝斯收据 -> 固定资产置顶；OCR 失败 -> 信息不足不瞎猜
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from core import ocrguard as g
from core import subject_tree as st
from core.ocr import OCRClient

FAILED = []


def check(name, got, want):
    ok = (got == want) if not callable(want) else want(got)
    print("%-4s %-52s got=%s" % ("PASS" if ok else "FAIL", name, got))
    if not ok:
        FAILED.append(name)


# 这张贝斯收据的**真实**华为 OCR 原文（2026-11 实测）
BASS_RAW = (
    '收 款 收 据\nNo\n207252\n客户：\n2026\n年\n月\n3.1.\n日\n名称：\n小张\n电话：\n'
    '金\n额\n货号\n名 称 及 规 格\n单位\n数 量\n单 价\n百十万千面\n十元\n角\n分\n'
    'besty 琪B353Pr棕色\n1099\n11099\n一存根笪二交款人红\n业级电钢\n十标西配\n'
    '合计\n佰\n拾\n万\n李\n佰玖\n拾\n玖\n元\n角\n分 ￥\n1099\n金 额\n发\n'
    '填票： 收款人： 子小 会计： 收款单位：'
)

print("=" * 78)
print("A. 金额抽取")
print("=" * 78)
amt, note = OCRClient._extract_amount(BASS_RAW)
check("贝斯收据金额 = 1099（不是日期碎片 3.1）", amt, 1099.0)
check("贝斯收据金额来源 = 小写金额栏货币符号", note, "currency-symbol")

check("标准日期不被当金额",
      OCRClient._extract_amount("开票日期:2024-05-12 金额 880.50")[0], 880.50)
check("增值税发票价税合计优先",
      OCRClient._extract_amount("价税合计 12345.67")[0], 12345.67)
check("单价栏货币符号不被当总金额",
      OCRClient._extract_amount("单价 ￥50.00 数量 2 合计 ￥1099.00")[0], 1099.00)
check("无金额时返回 0", OCRClient._extract_amount("收款收据")[0], 0.0)

print()
print("=" * 78)
print("B. 大写金额解析")
print("=" * 78)
check("真实大写 壹仟零佰玖拾玖元整 = 1099",
      g.parse_cn_amount("壹仟零佰玖拾玖元整"), 1099.0)
check("真实大写 壹万贰仟叁佰肆拾伍元整 = 12345",
      g.parse_cn_amount("壹万贰仟叁佰肆拾伍元整"), 12345.0)
check("带标签的大写 壹仟零玖拾玖 = 1099",
      g.parse_cn_amount("大写：壹仟零玖拾玖元整"), 1099.0)
check("票面表头『十元』不是金额",
      g.parse_cn_amount("百十万千面\n十元\n角\n分"), None)
check("手写收据大写栏碎片不臆造金额",
      g.parse_cn_amount("合计\n佰\n拾\n万\n李\n佰玖\n拾\n玖\n元"), None)

print()
print("=" * 78)
print("C. 交叉校验")
print("=" * 78)
cc = g.cross_check_amount(1099.0, BASS_RAW)
check("贝斯收据无假冲突", cc.get("conflict"), False)
cc2 = g.cross_check_amount(3.1, BASS_RAW)
check("大写不可读时不做校验（不误报）", cc2.get("checked"), False)
cc3 = g.cross_check_amount(3.1, "金额大写：壹仟零玖拾玖元整")
check("大写清晰且与数字矛盾时必须报冲突", cc3.get("conflict"), True)

print()
print("=" * 78)
print("D. 科目推荐")
print("=" * 78)


def recommend_from(extracted, voucher=None, filename="收据.jpg"):
    v = voucher or {"scene": "expense", "amount": 0, "subject": "",
                    "summary": "", "filename": filename}
    c = st.ctx_from_voucher(v, extracted, filename)
    return st.recommend(c)


extracted = {
    "ocr_real": True, "overall_confidence": 0.9, "reject": False,
    "raw_text": BASS_RAW,
    "fields": [
        {"name": "amount", "value": 1099.0, "confidence": 0.9},
        {"name": "suggested_subject", "value": "未识别", "confidence": 0.1},
        {"name": "item_name", "value": "besty 琪B353Pr棕色", "confidence": 0.95},
    ],
}
extracted["amount_cross_check"] = g.cross_check_amount(1099.0, BASS_RAW)
rec = recommend_from(extracted, {"scene": "expense", "amount": 1099.0,
                                 "subject": "", "summary": "", "filename": "收据.jpg"})
top = [(c.get("subject"), round(c.get("confidence", 0), 3))
       for c in rec.get("candidates", [])]
print("     候选:", top)
check("贝斯收据 Top1 = 固定资产", rec["candidates"][0]["subject"], "固定资产")
# Top2/Top3 会随 LLM 是否参与而变（LLM 会追加"管理费用"作为条件性备选，
# 其置信度有随机性），因此只断言**稳定不变量**：
#   固定资产恒为 Top1；低值易耗品必在候选内；管理费用不得置顶。
_subs = [c.get("subject") for c in rec.get("candidates", [])]
check("贝斯收据 低值易耗品在候选内", "低值易耗品" in _subs, True)
check("贝斯收据不得出现『管理费用』置顶",
      rec["candidates"][0]["subject"] != "管理费用", True)
check("贝斯收据 Top1 置信度高于其它候选",
      all(rec["candidates"][0]["confidence"] >= c["confidence"]
          for c in rec["candidates"][1:]), True)

# 去重逻辑：LLM 给出与决策树"同族但不同"的科目时不能被误当重复丢掉。
# 决策树里是「管理费用-办公费」，LLM 按制度判断应入「管理费用」——
# 这是两个不同的会计科目，语义价值恰恰在这里。
# 断言方式：跑真实链路，确认 LLM 的候选（若有）没被去重吞掉。
_llm_subs = [c.get("subject") for c in rec.get("candidates", [])
              if c.get("method") == "llm"]
print("     LLM 参与候选:", _llm_subs, "| llm_used =", rec.get("llm_used"))
if config.LLM_API_KEY and rec.get("llm_used"):
    check("LLM 的『管理费用』候选不被决策树去重吞掉",
          "管理费用" in _llm_subs, True)
else:
    print("SKIP  本次 LLM 未产出候选（随机性），跳过 LLM 去重断言")

# OCR 彻底失败：品名丢失 + 金额错误 -> 必须信息不足，不能瞎推管理费用
broken = {
    "ocr_real": True, "overall_confidence": 0.42, "reject": False,
    "raw_text": "收款收据 今收到 XX 金额叁元整 用途购买乐器",
    "fields": [{"name": "amount", "value": 3.1, "confidence": 0.2},
               {"name": "suggested_subject", "value": "未识别", "confidence": 0.1}],
}
broken["amount_cross_check"] = g.cross_check_amount(3.1, broken["raw_text"])
rec2 = recommend_from(broken)
check("OCR 失败 -> 信息不足熔断", rec2.get("insufficient"), True)
check("OCR 失败 -> 不输出任何候选", rec2.get("candidates"), [])

# 手工录入带摘要（报告场景一）：应给固定资产
rec3 = recommend_from(None, {"scene": "expense", "amount": 1099, "subject": "",
                             "summary": "购买贝琪B353Pro专业级电子琴一台及乐谱架",
                             "filename": ""})
top3 = [(c.get("subject"), round(c.get("confidence", 0), 3))
        for c in rec3.get("candidates", [])]
print("     候选:", top3)
check("手工录入电子琴 -> 固定资产", rec3["candidates"][0]["subject"], "固定资产")

# 手工录入、摘要为空（报告场景二）：应熔断而不是默认管理费用
rec4 = recommend_from(None, {"scene": "expense", "amount": 300, "subject": "",
                             "summary": "", "filename": ""})
check("手工空摘要 -> 信息不足", rec4.get("insufficient"), True)
check("手工空摘要 -> 无候选", rec4.get("candidates"), [])

# 回归：摘要只写在**分录**里（顶层 summary 为空）时不得误熔断。
# 真实故障：手工录入常只在 lines[].summary 写事由，旧实现只看顶层 summary，
# 把这类凭证误判为"无品名无摘要"→ 熔断 → 明明写了"出差报销 往返机票 高铁 住宿费"
# 却给不出任何科目建议。
_lines_only = {"scene": "travel", "amount": 88000, "subject": "管理费用",
               "summary": "",
               "lines": [{"summary": "出差报销 往返机票 高铁 住宿费", "debit": 88000, "credit": 0},
                         {"summary": "银行存款", "debit": 0, "credit": 88000}]}
_ex = {"ocr_real": False, "overall_confidence": 0.9, "reject": False, "raw_text": "",
       "fields": [{"name": "amount", "value": 88000, "confidence": 0.9},
                  {"name": "suggested_subject", "value": "管理费用", "confidence": 0.9}]}
_j = g.judge_insufficiency(_ex, _lines_only, "")
check("仅分录有摘要 -> 不误判信息不足", _j.get("insufficient"), False)
rec5 = recommend_from(_ex, _lines_only)
print("     候选:", [(c.get("subject"), round(c.get("confidence", 0), 3))
                     for c in rec5.get("candidates", [])])
check("仅分录有摘要 -> 给出科目建议", len(rec5.get("candidates") or []) >= 1, True)
check("仅分录有摘要 -> 差旅费置顶",
      rec5["candidates"][0]["subject"], "管理费用-差旅费")

# 回归：OCR 没读出品名时，build_lines_from_ocr 曾兜底填"票据报销"占位摘要，
# 下游把占位文字当成用户填写的业务描述 -> 凭空给出场景兜底科目。
# 真实故障：完全没写摘要的凭证，本应判"信息不足"，却给出了「管理费用-办公费」。
from agents.orchestrator import MultiAgentEngine  # noqa: E402

_eng = MultiAgentEngine()
_v_empty = {"amount": 300, "subject": "", "date": "", "summary": "",
            "scene": "expense", "lines": [], "options": {}}
_r_empty = _eng.deliberate("T_EMPTY_SUMMARY", _v_empty, "x.png")
_s_empty = _r_empty.get("subject_recommendation") or {}
check("完全无摘要 -> 熔断不输出候选",
      _s_empty.get("insufficient") is True and not _s_empty.get("candidates"), True)
check("完全无摘要 -> 不出现占位摘要『票据报销』",
      "票据报销" in json.dumps(_r_empty, ensure_ascii=False), False)

# 回归 3：票面与录入摘要冲突 —— 票据是原始凭证，票面说了算。
# 真实故障：用户先点"差旅超标样例"填了差旅摘要/88000，再上传 1099 元的
# 乐器收据，系统把手工摘要当成可靠描述，把乐器票据推荐成「管理费用-差旅费」。
_con_raw = (
    "收 款 收 据\nNo\n207252\n客户：\n2026\n年\n月\n3.1.\n日\n名称：\n小张\n电话：\n"
    "金\n额\n货号\n名 称 及 规 格\n单位\n数 量\n单 价\n百十万千面\n十元\n角\n分\n"
    "besty 琪B353Pr棕色\n1099\n11099\n一存根笪二交款人红\n业级电钢\n十标西配\n"
    "合计\n佰\n拾\n万\n李\n佰玖\n拾\n玖\n元\n角\n分 ￥\n1099\n金 额\n发\n"
    "填票： 收款人： 子小 会计： 收款单位：")
_c_amt, _ = OCRClient._extract_amount(_con_raw)
_c_item = g.extract_item_name(_con_raw)
_con_ex = {
    "ocr_real": True, "overall_confidence": 0.936, "reject": False, "raw_text": _con_raw,
    "fields": [{"name": "amount", "value": _c_amt, "confidence": 0.922},
               {"name": "suggested_subject", "value": "未识别", "confidence": 0.1},
               {"name": "item_name", "value": _c_item, "confidence": 0.95}]}
_con_ex["amount_cross_check"] = g.cross_check_amount(_c_amt, _con_raw)
_con_v = {
    "scene": "travel", "amount": 88000, "subject": "管理费用",
    "summary": "出差报销 北京 上海 往返机票 高铁 住宿费",
    "lines": [{"summary": "出差报销 北京 上海 往返机票 高铁 住宿费",
               "debit": 88000, "credit": 0},
              {"summary": "银行存款", "debit": 0, "credit": 88000}]}
_con_ctx = st.ctx_from_voucher(_con_v, _con_ex, "6b1641a2de42.jpg")
check("票面/录入冲突 -> 标记为冲突", _con_ctx.get("summary_source"), "conflict")
_con_rec = st.recommend(_con_ctx)
_con_cands = _con_rec.get("candidates") or []
check("票面/录入冲突 -> 固定资产置顶",
      _con_cands[0].get("subject") if _con_cands else None, "固定资产")
check("票面/录入冲突 -> 差旅费不得置顶",
      all(c.get("subject") != "管理费用-差旅费"
          for c in _con_cands[:1]), True)
check("票面/录入冲突 -> 冲突详情可追溯",
      bool((_con_rec.get("evidence_conflict") or {}).get("ticket_item")), True)

# 回归 4：warn 级规则不得剔除候选。
# 真实故障：12000 元客户招待费命中 R006（warn，须附招待申请单）后被直接剔除，
# 系统静默改推「管理费用-职工福利费」—— 科目被洗成福利费，
# 成本低估 + 制度违规被彻底掩盖。正确做法：科目仍是招待费，只提示补材料。
_ent_ex = {"ocr_real": True, "overall_confidence": 0.93, "reject": False,
           "raw_text": "餐饮服务 增值税普通发票 12000 元",
           "fields": [{"name": "amount", "value": 12000, "confidence": 0.92},
                      {"name": "suggested_subject", "value": "未识别", "confidence": 0.1},
                      {"name": "item_name", "value": "餐饮服务 增值税普通发票",
                       "confidence": 0.95}]}
_ent_v = {"scene": "expense", "amount": 12000, "subject": "管理费用-业务招待费",
          "summary": "客户业务招待餐费 2 人",
          "lines": [{"summary": "客户业务招待餐费 2 人", "debit": 12000, "credit": 0},
                    {"summary": "银行存款", "debit": 0, "credit": 12000}]}
_ent_rec = st.recommend(st.ctx_from_voucher(_ent_v, _ent_ex, "ent.jpg"))
_ent_cands = _ent_rec.get("candidates") or []
check("招待费超限额 -> 科目仍为业务招待费",
      _ent_cands[0].get("subject") if _ent_cands else None, "管理费用-业务招待费")
check("招待费超限额 -> 提示补材料而非换科目",
      any("招待申请单" in (c.get("path") or "") for c in _ent_cands[:1]), True)

# 回归 5：要素语境消歧 —— "办公场地租金"是租赁费，不是办公费。
_rent_v = {"scene": "expense", "amount": 30000, "subject": "管理费用",
           "summary": "办公场地租金 季度支付", "lines": []}
_rent_rec = st.recommend(st.ctx_from_voucher(_rent_v, None, "rent.jpg"))
_rent_cands = _rent_rec.get("candidates") or []
check("办公场地租金 -> 租赁费置顶",
      _rent_cands[0].get("subject") if _rent_cands else None, "管理费用-租赁费")

# 回归 6：票面与录入冲突时，最终判定必须转人工（不能"可以入账"）。
# 真实故障（用户第二次截图）：系统自己弹出"金额不一致，请人工核对"、
# 建议科目也改成了「固定资产」，最终判定却是「可以入账·不需要转人工」——
# 自相矛盾。录入内容与原始凭证矛盾时，系统不该拍板放行。
from core import arbitration as _arb          # noqa: E402

_cf = {"ticket_item": "besty 琪B353Pr棕色", "ticket_elements": ["设备"],
       "user_summary": "出差报销 北京 上海 往返机票 高铁 住宿费",
       "user_elements": ["交通", "住宿"]}
_final = _arb.resolve([], [{"agent": "rulekeeper", "vote": "accept", "confidence": 0.9}],
                       {"rulekeeper": 1.5}, voucher={"amount": 88000},
                       evidence_conflict=_cf)
check("票面/录入冲突 -> 最终判定为 flag（需转人工）", _final.get("decision"), "flag")
check("票面/录入冲突 -> 由 P1.5 层收敛",
      (_final.get("resolved_by") or {}).get("level"), "P1.5")
check("票面/录入冲突 -> 角色投票不能推翻",
      any(d.get("kind") == "role_overridden" for d in (_final.get("dissent_record") or [])),
      True)
# 无冲突时不受影响，仍走角色加权
_final2 = _arb.resolve([], [{"agent": "rulekeeper", "vote": "accept", "confidence": 0.9}],
                        {"rulekeeper": 1.5}, voucher={"amount": 88000})
check("无冲突 -> 不触发 P1.5 层",
      (_final2.get("resolved_by") or {}).get("level") != "P1.5", True)

# 回归 7：冲突时记账分录的科目必须跟着票面改，
# 否则界面上「建议科目=固定资产」与「分录科目=管理费用」自相矛盾。
from agents.orchestrator import _fill_subject_into_lines  # noqa: E402

_conf_v = {
    "amount": 88000, "subject": "管理费用", "scene": "travel",
    "summary": "出差报销 北京 上海 往返机票 高铁 住宿费",
    "lines": [{"summary": "出差报销 北京 上海 往返机票 高铁 住宿费",
               "debit": 88000, "credit": 0, "subject": "管理费用"},
              {"summary": "银行存款", "debit": 0, "credit": 88000,
               "subject": "银行存款"}]}
_conf_rec = {"evidence_conflict": _cf,
             "candidates": [{"subject": "固定资产", "confidence": 0.735}]}
_fill_subject_into_lines(_conf_v, _conf_rec)
_conf_line = _conf_v["lines"][0]
check("冲突 -> 分录科目改为票面判定结果",
      _conf_line.get("subject"), "固定资产")
check("冲突 -> 原科目留痕供核对",
      _conf_line.get("subject_before"), "管理费用")
check("冲突 -> 标注为推荐来源",
      _conf_line.get("subject_source"), "recommended")

print()
print("=" * 78)
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), FAILED))
    sys.exit(1)
print("ALL PASS")
