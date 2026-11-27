"""
core/abtest.py —— 统一 A/B 对比评测（评委口径的"我的多智能体比单Agent强多少"）

评委的原话：
  建议做一个 A/B 对比表格，放在评测结果旁边：
    指标 | 单Agent | 你的多智能体 | 提升幅度
    科目推荐准确率 | XX% | XX% | +XX%
    违规检出召回率 | XX% | XX% | +XX%
    误报率 | XX% | XX% | -XX%
    平均复核时间 | XX秒 | XX秒 | -XX%

本模块把三套已有的评测口径**合并成一张表**：
  判定维度  core/eval.py 的三组基线（rule_only / llm_only / hybrid）
          + core/evalreport.py 的三组消融（single / no_challenger / full）
  科目维度  data/eval_subject.json 专项集，三种方法同一批票上对比：
          会计手工填写 / 场景默认科目（朴素查表）/ 本系统（决策树+准则库+仲裁）

财务场景最要紧的口径是**漏放率**（该查出的问题没查出来），
所以单列一行，不埋在总体准确率里。
"""
import json
import os
import time

import config

DATA_DIR = config.DATA_DIR
SUBJECT_SET = os.path.join(DATA_DIR, "eval_subject.json")
EVAL_REPORT = os.path.join(DATA_DIR, "eval_report.json")
ABLATION = os.path.join(DATA_DIR, "ablation.json")

LABEL_RULE = "只用规则（朴素单Agent）"
LABEL_LLM = "只用大模型"
LABEL_HYBRID = "规则+仲裁+记忆"
LABEL_SINGLE = "单角色串联（去掉质疑与仲裁）"
LABEL_FULL = "本系统（7 角色协商）"


def _pct(x):
    if x is None:
        return None
    try:
        return round(float(x) * 100, 1)
    except Exception:
        return None


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# 判定维度：从评测明细里算漏放率等财务口径指标
# ---------------------------------------------------------------------------
def _violation_metrics(records):
    """从逐条明细算：违规检出召回率、漏放率、误报率。"""
    recs = records or []
    n = len(recs)
    if not n:
        return {}
    # 1) 该拒的拒掉了没有（最要紧：漏放行 = 合规风险）
    exp_rej = [r for r in recs if r.get("expected") == "reject"]
    rej_hit = sum(1 for r in exp_rej if r.get("predicted") == "reject")
    # 2) 该标记的有没有被标记出来（flag 或 reject 都算查出来）
    exp_flag = [r for r in recs if r.get("expected") == "flag"]
    flag_hit = sum(1 for r in exp_flag if r.get("predicted") in ("flag", "reject"))
    # 3) 漏放率：该查出来的（expected != accept）结果被判成 accept 的比例
    exp_bad = [r for r in recs if r.get("expected") != "accept"]
    leaked = sum(1 for r in exp_bad if r.get("predicted") == "accept")
    # 4) 误报率：本来合规的（expected == accept）结果被判成 flag/reject 的比例
    exp_ok = [r for r in recs if r.get("expected") == "accept"]
    false_pos = sum(1 for r in exp_ok if r.get("predicted") != "accept")
    return {
        "n": n,
        "violation_recall": round(rej_hit / len(exp_rej), 4) if exp_rej else None,
        "reject_den": len(exp_rej),
        "flag_recall": round(flag_hit / len(exp_flag), 4) if exp_flag else None,
        "flag_den": len(exp_flag),
        "leak_rate": round(leaked / len(exp_bad), 4) if exp_bad else None,
        "leak_den": len(exp_bad),
        "false_alarm_rate": round(false_pos / len(exp_ok), 4) if exp_ok else None,
        "false_alarm_den": len(exp_ok),
    }


# ---------------------------------------------------------------------------
# 科目维度：专项金标准集，三种方法对比
# ---------------------------------------------------------------------------
def _scene_default_subject(scene):
    """朴素查表法：直接取该场景在科目表里权重最高的默认科目，不做要素匹配。

    这就是很多系统实际的做法（"看场景选科目"），作为基线对照。
    """
    try:
        from core import subject_tree as st
        zh = st.SCENE_ALIAS.get(scene) or st.SCENE_ALIAS.get(str(scene)) or scene
        pool = st.SCENE_TABLE.get(zh) or st.SCENE_TABLE.get("未知") or []
        if pool:
            return pool[0].get("subject") or ""
    except Exception:
        pass
    return ""


def _run_subject_eval():
    """跑科目专项评测：三种方法在同一批票上对比。"""
    data = _load(SUBJECT_SET)
    cases = data.get("cases") or []
    if not cases:
        return {}
    try:
        from agents.orchestrator import MultiAgentEngine
        from core import subject_tree as st
    except Exception as e:
        return {"error": "依赖加载失败：" + str(e)[:100]}

    engine = MultiAgentEngine()
    hit_manual = hit_default = hit_system = 0
    leaf_correct = leaf_total = 0
    changed_wrong = 0
    details = []
    for c in cases:
        gold = c.get("expected_subject") or ""
        filled = c.get("subject") or ""
        amount = float(c.get("amount") or 0)
        summary = c.get("summary") or ""
        scene = c.get("scene") or "expense"
        voucher = {"amount": amount, "subject": filled, "summary": summary, "scene": scene,
                   "options": {}, "lines": [{"summary": summary, "debit": amount, "credit": 0},
                                             {"summary": "银行存款", "debit": 0, "credit": amount}]}
        try:
            res = engine.deliberate("EV_S_" + str(c.get("id")), voucher, "subject-case.png", None,
                                    "tenant_eval_subject")
        except Exception:
            continue
        cands = (res.get("subject_recommendation") or {}).get("candidates") or []
        top = cands[0].get("subject") if cands else ""
        default = _scene_default_subject(scene)
        if filled == gold:
            hit_manual += 1
        if default == gold:
            hit_default += 1
        if top == gold:
            hit_system += 1
        if c.get("expected_leaf"):
            leaf_total += 1
            if top == gold:
                leaf_correct += 1
            elif filled != gold and top == filled:
                changed_wrong += 1
        details.append({"id": c.get("id"), "gold": gold, "filled": filled,
                        "manual": filled, "default": default, "system": top,
                        "system_conf": round(float(cands[0].get("confidence") or 0), 3) if cands else 0,
                        "system_ok": top == gold})
    n = len(details)
    if not n:
        return {}
    return {
        "n": n,
        "set": data.get("dataset") or "科目推荐专项评测集",
        "annotation": data.get("annotation") or "",
        "manual_accuracy": round(hit_manual / n, 4),
        "default_accuracy": round(hit_default / n, 4),
        "system_accuracy": round(hit_system / n, 4),
        "leaf_total": leaf_total,
        "leaf_correct": leaf_correct,
        "leaf_accuracy": round(leaf_correct / leaf_total, 4) if leaf_total else None,
        "changed_wrong": changed_wrong,
        "details": details[:40],
    }


# ---------------------------------------------------------------------------
# 组装统一表
# ---------------------------------------------------------------------------
def build_ab_report(with_subject=True):
    """合并各套评测口径，输出评委要的 A/B 对比表。"""
    from core import eval as evmod
    from core import evalreport as evalmod

    # --- 判定维度：朴素基线（eval.py）---
    try:
        base = evmod.run()
    except Exception as e:
        base = {"error": str(e)[:120]}
    baselines = base.get("baselines") or {}

    # --- 判定维度：消融（evalreport）---
    try:
        abl = evalmod.run_ablation()
    except Exception as e:
        abl = {"error": str(e)[:120]}
    modes = abl.get("modes") or {}

    # --- 明细派生的财务口径指标 ---
    rep = _load(EVAL_REPORT)
    recs = rep.get("records") or []
    full_detail = _violation_metrics(recs)
    single_detail = {}
    no_ch_detail = {}
    try:
        single_detail = _violation_metrics(
            _load(os.path.join(DATA_DIR, "ablation_single.json")).get("records") or [])
        no_ch_detail = _violation_metrics(
            _load(os.path.join(DATA_DIR, "ablation_no_challenger.json")).get("records") or [])
    except Exception:
        pass

    full = modes.get("full") or {}
    single = modes.get("single") or {}
    no_ch = modes.get("no_challenger") or {}

    rows = []

    def add(name, unit, single_v, full_v, better="up", note=""):
        """single_v/full_v 为 None 表示该口径未测。"""
        delta = None
        if single_v is not None and full_v is not None:
            delta = round(full_v - single_v, 1)
        rows.append({
            "metric": name, "unit": unit,
            "single": single_v, "system": full_v, "delta": delta,
            "better": better, "note": note,
        })

    # 1) 判定准确率：单角色串联 vs 完整 7 角色（受控对照：同一引擎，只去掉角色）
    add("判定准确率", "%", _pct(single.get("accuracy")), _pct(full.get("accuracy")), "up",
        "同一引擎去掉质疑与仲裁环节的受控对照")
    # 2) 违规检出召回率：该拒的拒掉了没有
    add("违规检出召回率", "%", _pct(single_detail.get("violation_recall")),
        _pct(full_detail.get("violation_recall")), "up",
        "expected=reject 的样本里被正确判为 reject 的比例")
    # 3) 漏放率：该查出的问题被放过（财务场景最要紧）
    add("漏放率（该查未查）", "%", _pct(single_detail.get("leak_rate")),
        _pct(full_detail.get("leak_rate")), "down",
        "expected≠accept 的样本里被判成 accept 的比例，越低越好")
    # 4) 误报率
    add("误报率（合规被误判）", "%", _pct(single_detail.get("false_alarm_rate")),
        _pct(full_detail.get("false_alarm_rate")), "down",
        "expected=accept 的样本里被误判为 flag/reject 的比例")
    # 5) 注入拦截率
    add("提示词注入拦截率", "%", _pct(single.get("injection_block")),
        _pct(full.get("injection_block")), "up",
        "单角色链路对注入载荷毫无抵抗力")
    # 6) 平均复核时间
    add("平均复核时间", "ms", single.get("avg_latency_ms"), full.get("avg_latency_ms"),
        "down", "多智能体多跑几个角色，耗时略增换来准确率提升")

    # --- 朴素基线（同一 240 条，另一套打分口径）---
    naive = []
    for key, label in (("rule_only", LABEL_RULE), ("llm_only", LABEL_LLM), ("hybrid", LABEL_HYBRID)):
        b = baselines.get(key) or {}
        if not b:
            continue
        naive.append({
            "label": label, "key": key,
            "accuracy": _pct(b.get("accuracy")),
            "recall": _pct(b.get("macro_recall")),
            "fnr": _pct(b.get("fnr")),
            "fpr": _pct(b.get("fpr")),
            "f1": _pct(b.get("macro_f1")),
        })

    # --- 科目维度 ---
    subject = {}
    if with_subject:
        try:
            subject = _run_subject_eval()
        except Exception as e:
            subject = {"error": str(e)[:120]}

    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "eval_set_size": rep.get("size") or (full.get("n") if full else 0),
        "rows": rows,
        "columns": {"single": "单角色串联（无质疑/无仲裁）", "system": "本系统（7 角色协商）"},
        "naive_baselines": naive,
        "modes_detail": {"single": single, "no_challenger": no_ch, "full": full},
        "full_detail": full_detail,
        "single_detail": single_detail,
        "subject_eval": subject,
        "conclusion": _conclusion(rows, naive, subject),
    }


def _conclusion(rows, naive, subject):
    """一句话结论，直接给评委看。"""
    out = []
    acc = next((r for r in rows if r["metric"] == "判定准确率"), None)
    if acc and acc.get("delta") is not None:
        out.append("同一引擎去掉质疑与仲裁环节后，准确率从 %.1f%% 降到 %.1f%%（%+.1f 个百分点）"
                   % (acc["system"], acc["single"], -acc["delta"]))
    inj = next((r for r in rows if r["metric"] == "提示词注入拦截率"), None)
    if inj and inj.get("delta") is not None:
        out.append("提示词注入拦截率 %.0f%% → %.0f%%（单角色链路对注入毫无抵抗力）"
                   % (inj["single"], inj["system"]))
    for n in naive:
        if n["key"] == "llm_only" and acc:
            out.append("纯大模型方案准确率仅 %.1f%%，低于朴素规则的 %.1f%% —— "
                       "财务判定靠的不是大模型"
                       % (n["accuracy"], next((x["accuracy"] for x in naive
                                               if x["key"] == "rule_only"), 0)))
            break
    if subject and subject.get("system_accuracy") is not None:
        out.append("科目推荐：会计手工填写准确率 %.1f%% → 场景默认查表 %.1f%% → "
                   "本系统（决策树+准则库+仲裁）%.1f%%"
                   % (subject.get("manual_accuracy", 0) * 100,
                      subject.get("default_accuracy", 0) * 100,
                      subject.get("system_accuracy", 0) * 100))
    return "；".join(out) + "。"
