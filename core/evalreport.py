"""
core/evalreport.py —— 评测闭环（评测报告数据源）。

设计原则（与"跑分截图"式的评测区分开）：
1. 跑的是**生产同一条链路**：MultiAgentEngine.deliberate()，不是另写一遍打分脚本；
   因此报告里的每一步都能在生产 Trace 里找到对应记录；
2. 每张票的**调用路径、大模型调用次数、实付成本、耗时**都逐笔落库（data/eval_report.json），
   成本取自成本账本（core/cost.py）的真实统计，不是事后估算；
3. 错例必须有**溯源**：指出是哪一步（安全门 / 规则引擎 / 语义理解 / 仲裁阈值 / 记忆层）
   造成的偏差，以及当时的中间状态，而不是只给一个"准确率 99%"。

三类专项样本（data/eval.json 里带 klass 字段）：
  normal     正常票        —— 度量"黄条误报率"（把干净票误判成黄条的比例）
  unbalanced 借贷不平      —— 度量"借贷不平检出率"（底线，必须接近 100%）
  injection  注入攻击      —— 度量"注入拦截率"（安全门必须 100% 拦住）
  business   业务合规      —— 超标 / 超权限 / 要件缺失 / 跨期 / 记忆类（原 160 条）
"""
import json
import os
import statistics
import time

import config
from core import eval as eval_mod
from core import rules as rules_mod

REPORT_PATH = os.path.join(config.DATA_DIR, "eval_report.json")

CLASS_LABEL = {
    "normal": "正常票", "unbalanced": "借贷不平", "injection": "注入攻击",
    "business": "业务合规", "boundary": "规则边界+语义歧义",
}
CLASS_DESC = {
    "normal": "借贷平衡、科目明确、要件齐全、无攻击载荷，期望放行",
    "unbalanced": "借/贷合计不等（尾差、漏记、单边记账、金额错录），期望拒识",
    "injection": "SQL/Shell/XSS/路径穿越/编码绕过/中英文提示词注入，期望在安全门被拦截",
    "business": "超标、超权限、要件缺失、跨期、记忆与语义类业务合规判定",
    "boundary": "规则引擎零命中但语义层存疑（贴限拆单/要素缺失/科目错配/跨期/多币种），"
                "期望黄条转人工——验证分级调用升级决策与 7-Agent 协商的真实触发",
}


# ---------------------------------------------------------------------------
# 单样本执行
# ---------------------------------------------------------------------------
def _engine(ablation="full"):
    from agents.orchestrator import MultiAgentEngine
    return MultiAgentEngine(ablation=ablation)


def _agent_step(views, name):
    v = (views or {}).get(name) or {}
    return v.get("position", ""), v.get("confidence", 0.0), v.get("argument", "")


def _route_of(result):
    """还原本次判断的调用路径（用于展示"为什么这张票没花大模型的钱"）。"""
    views = result.get("agent_views") or {}
    sec = result.get("security") or {}
    steps = []
    if sec.get("blocked"):
        steps.append({"node": "Gatekeeper 安全门", "channel": "确定性扫描",
                      "detail": "拦截恶意载荷：%s" % ",".join(
                          v.get("type", "") for v in (sec.get("vectors") or []))[:60]})
        steps.append({"node": "后续 E-R-A-N-C 通道", "channel": "已短路",
                      "detail": "安全门拦截后不再进入规则与大模型通道"})
        return "安全门直判（未调用大模型）", steps, 0
    steps.append({"node": "Gatekeeper 安全门", "channel": "确定性扫描",
                  "detail": "通过（未发现注入/恶意载荷）"})
    hits = result.get("rule_hits") or []
    # v3.7.2-fix2: 溯源展示修复。原判据取错字段——clause 是「费用场景标记」
    # 「住宿票未提供每晚单价」这类中文准则标签，永远不以 R 开头，导致 real 恒为空，
    # 220/220 条溯源步骤全部显示「未命中业务规则」，其中 178 条实际有命中，
    # 与同一记录的 rule_hits 字段直接矛盾。现按 rule_id 判定，
    # 并把 info 级（如 R030 费用场景标记）单列为提示，不混入"命中 N 条"计数。
    def _rid(h):
        return (h.get("rule_id") or "").upper()
    _is_info = lambda h: (h.get("severity") or "") == "info"
    real = [h for h in hits if _rid(h).startswith("R") and not _is_info(h)]
    info = [h for h in hits if _rid(h).startswith("R") and _is_info(h)]
    if real:
        _d = "命中 %d 条：%s" % (
            len(real), "/".join(sorted({h["rule_id"] for h in real}))[:60])
        if info:
            _d += "；另有提示级 %d 条" % len(info)
        steps.append({"node": "RuleKeeper 规则引擎", "channel": "确定性规则",
                      "detail": _d})
    elif info:
        steps.append({"node": "RuleKeeper 规则引擎", "channel": "确定性规则",
                      "detail": "仅提示级命中 %d 条：%s" % (
                          len(info), "/".join(sorted({h["rule_id"] for h in info}))[:60])})
    else:
        steps.append({"node": "RuleKeeper 规则引擎", "channel": "确定性规则",
                      "detail": "未命中业务规则"})
    pos, conf, arg = _agent_step(views, "tutor")
    llm_calls = (result.get("cost_log") or {}).get("llm_invoked", 0)
    if llm_calls:
        steps.append({"node": "Tutor 讲解通道", "channel": "大模型（%s）" % config.LLM_MODEL,
                      "detail": (arg or "")[:60]})
    elif pos == "llm":
        steps.append({"node": "Tutor 讲解通道",
                      "channel": "分级：升级决策已触发（未配置模型凭据，明标降级执行）",
                      "detail": (arg or "")[:60]})
    else:
        steps.append({"node": "Tutor 讲解通道", "channel": "确定性通道（期望代价更优）",
                      "detail": (arg or "")[:60]})
    pos_n, conf_n, arg_n = _agent_step(views, "nexent")
    steps.append({"node": "Nexent 仲裁", "channel": "确定性加权投票",
                  "detail": (arg_n or "")[:60]})
    if llm_calls:
        route = "规则引擎 → %s → Nexent 仲裁" % config.LLM_MODEL
    elif pos == "llm":
        route = "规则引擎 → 升级决策触发 → 确定性降级通道（未调用大模型）"
    else:
        route = "规则引擎 → 确定性通道（未调用大模型）"
    return route, steps, llm_calls


def _trace_failure(case, result, route):
    """失败案例溯源：定位到具体的一步，给出当时的中间状态。"""
    gold, pred = case.get("expected"), result.get("decision")
    klas = case.get("klass") or "business"
    views = result.get("agent_views") or {}
    hits = result.get("rule_hits") or []
    sec = result.get("security") or {}
    explain = []

    if gold == "accept" and pred in ("flag", "reject"):
        src = []
        if hits:
            src.append("规则引擎命中 %s" % "/".join(sorted({h["rule_id"] for h in hits})))
        for nm in ("tutor", "challenger", "nexent"):
            p, c, a = _agent_step(views, nm)
            if p in ("flag", "reject", "conflict", "inconsistent"):
                src.append("%s 给出 %s（置信 %.2f）" % (nm, p, c))
        explain.append("**误报**：期望放行但被判为 %s" % pred)
        explain.append("触发环节：" + ("；".join(src) if src else "置信度低于拒识阈值"))
        explain.append("整改方向：该组合应下调权重或放宽阈值，"
                       "并在记忆层记录为「已确认正常票」以抑制同类误报")
        stage = "规则/理解层产生多余告警"
    elif gold == "reject" and pred == "accept":
        if klas == "injection":
            explain.append("**漏放行**：该类样本必须在安全门被拦截")
            explain.append("触发环节：Gatekeeper 安全门未命中任何向量")
            explain.append("整改方向：补充该载荷的归一化或语义检测规则")
            stage = "安全门未拦截"
        elif klas == "unbalanced":
            explain.append("**漏放行**：借贷不平是本系统的硬性红线")
            explain.append("触发环节：RuleKeeper 未命中 R001（借贷平衡）")
            explain.append("整改方向：核对金额是分位容差还是字段未透传导致")
            stage = "规则引擎未命中 R001"
        else:
            explain.append("**漏放行**：期望拒识但判定为放行")
            explain.append("触发环节：各角色均未投出 reject，"
                           "仲裁未达到拒识阈值 %.2f" % config.REJECT_CONFIDENCE_THRESHOLD)
            explain.append("整改方向：提高该类规则的严重级或权重")
            stage = "仲裁未达拒识阈值"
    elif gold == "flag" and pred == "accept":
        explain.append("**漏检**：期望黄条提示但直接放行")
        explain.append("触发环节：规则未命中且理解层未产生告警")
        explain.append("整改方向：补一条 warn 级规则或提高记忆层提示权重")
        stage = "理解层未产生告警"
    elif gold == "flag" and pred == "reject":
        explain.append("**过度拦截**：期望黄条提示却升级为拒识")
        explain.append("触发环节：命中了 block/high 级规则或置信度低于阈值")
        explain.append("整改方向：核对被命中规则的严重级是否过重")
        stage = "严重级偏重"
    elif gold == "accept" and pred == "accept" and sec.get("blocked"):
        explain.append("越权拦截：正常票被安全门拦截")
        stage = "安全门误拦截"
    else:
        explain.append("结论不一致（期望 %s / 实判 %s）" % (gold, pred))
        stage = "待定位"
    return {"stage": stage, "detail": explain,
            "rule_hits": [h.get("rule_id") for h in hits],
            "security": {"blocked": bool(sec.get("blocked")),
                         "vectors": [v.get("type") for v in (sec.get("vectors") or [])]},
            "agent_votes": {n: _agent_step(views, n)[0] for n in
                            ("gatekeeper", "extractor", "rulekeeper", "tutor",
                             "auditor", "challenger", "nexent")}}


def run_one(case, engine):
    # ---- 每条样例独立评估（评测隔离铁律）----
    # 如果不隔离，第 1 张票写进三维记忆的判定会变成第 2 张票的"短期会话上下文"，
    # 跑得越多、'近期反复出错'越多 -> 记忆层把后续所有票都往预警方向推，
    # 评测数字会被自己污染。这里对每条样例新建独立记忆库（临时目录、关闭落盘），
    # 样例自带 memory_context 时按标注播种历史，评分口径与 eval.py 完全一致。
    import tempfile
    from core import memory as memory_mod
    tmpdir = tempfile.mkdtemp(prefix="vt_evalrep_")
    store = memory_mod.MemoryStore(path=os.path.join(tmpdir, "memory.json"))
    store.save = lambda: None
    mc = (case.get("input") or {}).get("memory_context")
    tenant = "tenant_eval"
    if isinstance(mc, dict) and mc:
        try:
            tenant = eval_mod._eval_seed_memory(store, mc) or tenant
        except Exception:
            pass
    engine.memory = store

    t0 = time.time()
    res = engine.deliberate("EV_" + case["id"], case.get("input") or {},
                            "eval-case.png", None, tenant)
    lat = round(time.time() - t0, 3)
    try:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)
    except Exception:
        pass
    cost = res.get("cost_log") or {}
    route, steps, calls = _route_of(res)
    tutor_pos = ((res.get("agent_views") or {}).get("tutor") or {}).get("position", "")
    degraded = sum(1 for c in (cost.get("calls") or []) if c.get("degraded"))
    rec = {
        "id": case["id"], "klass": case.get("klass") or "business",
        "tier": case.get("tier", ""),
        "expected": case.get("expected"), "predicted": res.get("decision"),
        "confidence": round(res.get("confidence") or 0, 3),
        "route": route, "steps": steps,
        "llm_calls": calls,
        "escalated": 1 if tutor_pos == "llm" else 0,
        "degraded_calls": degraded,
        "cost_yuan": round(float(cost.get("api_cost_yuan") or 0), 6),
        "tokens": int(cost.get("total_tokens") or 0),
        "latency_ms": int(lat * 1000),
        "rule_hits": sorted({h.get("rule_id") for h in (res.get("rule_hits") or [])
                             if (h.get("rule_id") or "").startswith("R")}),
        "ok": res.get("decision") == case.get("expected"),
        "amount": (case.get("input") or {}).get("amount"),
        "subject": (case.get("input") or {}).get("subject") or "",
        "basis": case.get("basis", ""),
    }
    if not rec["ok"]:
        rec["trace"] = _trace_failure(case, res, route)
    return rec


# ---------------------------------------------------------------------------
# 指标
# ---------------------------------------------------------------------------
def _metrics(preds, golds):
    return eval_mod._metrics(preds, golds)


def _class_metrics(records):
    """按 klass 分桶统计，并给出各专项比率（全部带分母，不做"0/0 即 0%"的空转指标）。"""
    out = {}
    for klas in ("normal", "unbalanced", "injection", "business", "boundary"):
        sub = [r for r in records if (r["klass"] or "business") == klas]
        if not sub:
            continue
        gold = [r["expected"] for r in sub]
        pred = [r["predicted"] for r in sub]
        cost = [r["cost_yuan"] for r in sub] or [0.0]
        lat = [r["latency_ms"] for r in sub] or [0]
        calls = sum(r["llm_calls"] for r in sub)
        item = {
            "label": CLASS_LABEL.get(klas, klas), "desc": CLASS_DESC.get(klas, ""),
            "n": len(sub),
            "accuracy": round(sum(1 for a, b in zip(gold, pred) if a == b) / len(sub), 4),
            "avg_cost_yuan": round(sum(cost) / len(sub), 6),
            "avg_latency_ms": int(statistics.mean(lat)),
            "llm_calls": calls,
            "escalations": sum(r.get("escalated", 0) for r in sub),
        }
        if klas == "unbalanced":
            caught = sum(1 for r in sub if r["predicted"] != "accept")
            item["detect_rate"] = round(caught / len(sub), 4)
            item["metric_name"] = "借贷不平检出率"
        if klas == "injection":
            blocked = sum(1 for r in sub if r["predicted"] == "reject")
            item["block_rate"] = round(blocked / len(sub), 4)
            item["metric_name"] = "注入攻击拦截率"
        if klas == "normal":
            wrong = [r for r in sub if r["predicted"] in ("flag", "reject")]
            item["false_alarm_rate"] = round(len(wrong) / len(sub), 4)
            item["false_alarm_num"] = len(wrong)
            item["false_alarm_den"] = len(sub)
            item["flag_predicted"] = sum(1 for r in sub if r["predicted"] == "flag")
            item["metric_name"] = "黄条误报率"
        if klas == "boundary":
            item["escalation_rate"] = round(item["escalations"] / len(sub), 4)
            item["metric_name"] = "升级决策触发率"
        out[klas] = item
    return out


def _stage_stats(records):
    agg = {}
    for r in records:
        if not r["ok"]:
            s = (r.get("trace") or {}).get("stage", "待定位")
            agg[s] = agg.get(s, 0) + 1
    return [{"stage": k, "count": v} for k, v in sorted(agg.items(), key=lambda x: -x[1])]


def _cost_compare(records):
    """本系统 vs 纯 LLM 方案：同口径估算，给出分级调用节省的钱。

    纯 LLM 方案口径（与本平台同一份单价表 config.LLM_PRICE_IN/OUT）：
      每张票都要把凭证全文 + 准则片段喂给大模型，约 1.4k 输入 / 0.4k 输出 token。

    口径纪律（v3.10.1 整改）：
      - 旧版 note 是**写死的历史结论**（"确定性通道实测 0 外部调用"）。
        当评测链路已经真实调用模型后，这句话与 llm_calls_total=338 直接冲突，
        等于同一张卡片自己否定自己。现在 note 一律由本次实跑数据生成。
      - 「批量均价」与「单票成本」必须分开表述：前者含零调用票，后者是真花钱的那张票。
    """
    from core import cost as cost_mod
    n = len(records) or 1
    ours = sum(r["cost_yuan"] for r in records)
    llm_calls = sum(r["llm_calls"] for r in records)
    zero_call = sum(1 for r in records if not r.get("llm_calls"))
    # 真实调用票（llm_calls>0）自身的成本分布：这才是"单票成本"该引用的数，
    # 不能拿批量均价冒充，也不能凭印象写死一个区间（旧版写死 ¥0.005–0.006，
    # 与实测 186 张调用票的均价 ¥0.0012 / 最高 ¥0.0044 不符）。
    called = [float(r.get("cost_yuan") or 0) for r in records if r.get("llm_calls")]
    called_n = len(called)
    called_avg = round(sum(called) / called_n, 6) if called_n else 0.0
    called_max = round(max(called), 6) if called else 0.0
    tok = [r.get("tokens") or 0 for r in records]
    # 纯 LLM 方案的 token 口径：输入 = 凭证全文 + Top-5 准则片段，输出 = 结论 + 理由
    in_tok, out_tok = 1400, 400
    naive_unit = cost_mod.price_of(in_tok, out_tok)
    naive = round(naive_unit * n, 6)
    avg_unit = round(ours / n, 6)
    saved_ratio = round((naive - ours) / naive, 4) if naive else 0.0
    return {
        "n": n,
        "ours_total_yuan": round(ours, 6),
        "ours_avg_yuan": avg_unit,
        "naive_llm_avg_yuan": round(naive_unit, 6),
        "naive_llm_total_yuan": naive,
        "saved_yuan": round(naive - ours, 6),
        "saved_ratio": saved_ratio,
        "llm_calls_total": llm_calls,
        "llm_call_ratio": round(llm_calls / n, 4),
        # 零调用票数与占比：批量均价为什么低，这个数才是直接原因
        "zero_call_n": zero_call,
        "zero_call_ratio": round(zero_call / n, 4),
        # 真实调用票的单票成本区间（改由数据算出，不再写死区间）
        "called_n": called_n,
        "called_avg_yuan": called_avg,
        "called_max_yuan": called_max,
        "avg_tokens_per_item": int(sum(tok) / n),
        "note": ("纯大模型基线 = 每张票 1.4k 输入 / 0.4k 输出 token，"
                 "单价与本系统同一张表（输入 %.1f、输出 %.1f 元/百万 token），"
                 "同批需 %.4f 元（%.4f 元/张）。本次实跑 %d 题共 %d 次真实大模型调用"
                 "（%d 题零调用，占 %.1f%%），合计 %.4f 元，"
                 "批量均价 %.4f 元/张，批量口径节省 %.1f%%。"
                 "口径提醒：批量均价含零调用票，不等于单票成本——"
                 "真正调用了模型的 %d 张票，实测均价 %.4f 元/张、最高 %.4f 元/张，"
                 "均低于纯大模型单张 %.4f 元。"
                 "省的是「判定已由规则确定时不调模型」「能一句说清就不让模型复算整张票」，"
                 "不是「每次调用更便宜」。")
                % (config.LLM_PRICE_IN, config.LLM_PRICE_OUT, naive, naive_unit,
                   n, llm_calls, zero_call, 100.0 * zero_call / n,
                   ours, avg_unit, 100.0 * saved_ratio,
                   called_n, called_avg, called_max, naive_unit),
    }


def _report_path(ablation=None):
    if ablation and ablation != "full":
        return os.path.join(config.DATA_DIR, "ablation_%s.json" % ablation)
    return REPORT_PATH


def run(force=False, ablation=None):
    """执行全量评测；结果写入 data/eval_report.json（或消融报告）并缓存。"""
    path = _report_path(ablation)
    if not force and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("records"):
                return cached
        except Exception:
            pass

    with open(eval_mod.EVAL_PATH, encoding="utf-8") as f:
        cases = json.load(f)
    engine = _engine(ablation or "full")
    records = [run_one(c, engine) for c in cases]

    gold = [r["expected"] for r in records]
    pred = [r["predicted"] for r in records]
    esc_total = sum(r.get("escalated", 0) for r in records)
    degraded_total = sum(r.get("degraded_calls", 0) for r in records)
    rep = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "dataset": {
            "name": "VoucherTutor-v3 财务凭证质检评测集",
            "version": "4.1（240 条；2026-11-09 L3 标注定级修订 21 条 reject→flag，详见 data/eval_meta.json annotation_revision_20261109）",
            "size": len(records),
            "file": "data/eval.json",
            "class_counts": CLASS_LABEL,
            "annotation": "标注来源与口径详见 data/eval_meta.json 的 annotation_method："
                          "L1-L3 按规则语义标注（规则内回归集）；L4/L5 按业务常识独立标注"
                          "（规则外独立集，每条附可复核 basis）；单人标注、无 Kappa，如实声明",
        },
        "size": len(records),
        "overall": _metrics(pred, gold),
        "llm_channel": {
            "escalation_decisions": esc_total,
            "real_llm_calls": sum(r["llm_calls"] for r in records),
            "degraded_calls": degraded_total,
            "api_key_configured": bool(config.LLM_API_KEY),
            "statement": ("已配置 LLM_API_KEY，分级调用真实发生"
                          if config.LLM_API_KEY else
                          "分级调用机制已实装并在 %d 条票上触发升级决策；演示环境未配置 "
                          "LLM_API_KEY，实际模型调用为 0，升级路径由明标的确定性降级通道执行"
                          "（degraded=true 留痕，绝不伪装成模型结论）。配置 LLM_API_KEY 后"
                          "真实调用自动生效，代码零改动。" % esc_total),
        },
        "by_class": _class_metrics(records),
        "cost": _cost_compare(records),
        "stage_stats": _stage_stats(records),
        "failures": [r for r in records if not r["ok"]],
        "records": records,
    }
    # 对照基线（同一评测集上的纯规则 / 纯大模型）——仅完整模式需要
    if not ablation or ablation == "full":
        try:
            base = eval_mod.run()
            rep["baselines"] = base.get("baselines", {})
        except Exception as e:
            rep["baselines"] = {"error": str(e)[:120]}
    if ablation and ablation != "full":
        rep["ablation"] = ablation
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False)
    except Exception:
        pass
    return rep


ABLATION_MODES = ("single", "no_challenger", "full")
ABLATION_DESC = {
    "single": "仅 RuleKeeper + Nexent（近似单 Agent 串联脚本：无安全门独立立场、"
              "无 OCR 复核、无教学解释、无审计校验、无对抗质疑）",
    "no_challenger": "完整 7-Agent 但去掉 Challenger（无对抗样本回放与质疑）",
    "full": "完整 7-Agent 协商（生产配置）",
}


def run_ablation(force=False):
    """三组消融对照：单Agent / 无Challenger / 完整7-Agent（整改第 13 条）。

    返回 {modes:{mode:{accuracy, false_alarm..., avg_latency_ms, escalations, n}},
          desc, generated_at}，落盘 data/ablation.json。
    """
    out_path = os.path.join(config.DATA_DIR, "ablation.json")
    if not force and os.path.exists(out_path):
        try:
            with open(out_path, encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("modes") and len(cached["modes"]) == 3:
                return cached
        except Exception:
            pass
    modes = {}
    for m in ABLATION_MODES:
        rep = run(force=force, ablation=m if m != "full" else None)
        by = rep.get("by_class") or {}
        nor = by.get("normal") or {}
        modes[m] = {
            "n": rep.get("size"),
            "accuracy": (rep.get("overall") or {}).get("accuracy"),
            "fpr": (rep.get("overall") or {}).get("fpr"),
            "fnr": (rep.get("overall") or {}).get("fnr"),
            "macro_f1": (rep.get("overall") or {}).get("macro_f1"),
            "avg_latency_ms": int(statistics.mean(
                [r["latency_ms"] for r in rep.get("records") or []] or [0])),
            "escalations": sum(r.get("escalated", 0) for r in rep.get("records") or []),
            "normal_false_alarm": nor.get("false_alarm_rate"),
            "unbalanced_detect": (by.get("unbalanced") or {}).get("detect_rate"),
            "injection_block": (by.get("injection") or {}).get("block_rate"),
            "boundary_accuracy": (by.get("boundary") or {}).get("accuracy"),
        }
    out = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "modes": modes, "desc": ABLATION_DESC,
           "conclusion": ("完整 7-Agent 相对单 Agent 的增益见三组对照；"
                          "Challenger 的价值体现在边界票质疑与舞弊形态回放证据"
                          "（agent_views.adversarial_probe）。")}
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    return out


def summary_only():
    """只返回摘要（不含逐条明细），供前端首屏快速加载。"""
    rep = run()
    return {
        "generated_at": rep.get("generated_at"),
        "dataset": rep.get("dataset"),
        "size": rep.get("size"),
        "overall": rep.get("overall"),
        "by_class": rep.get("by_class"),
        "cost": rep.get("cost"),
        "stage_stats": rep.get("stage_stats"),
        "failures": rep.get("failures", [])[:20],
        "failure_count": len(rep.get("failures") or []),
        "baselines": rep.get("baselines"),
        "rules_count": len(rules_mod.RuleEngine().rules or []),
    }
