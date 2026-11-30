"""
core/eval.py —— 评测体系（修复硬伤八"只为证明便宜"）。
- 对评测集分别运行 规则-only / LLM-only / 混合(本系统) 三种策略；
- 输出 precision / recall / F1 / 误报率(FPR) / 漏报率(FNR)；
- 给出三者对比，证明本系统相对 baseline 的质量优势（而非仅成本）。

L4（规则外）增量层（仅作用于 _hybrid，不改动 _ctx/_rule_only/_llm_only/_metrics/run）：
  * 语义常识层（_eval_semantic_hits）：单凭本凭证即可判定的业务常识异常；
  * 三维记忆层（_eval_memory_hits）：调用 core/memory.py 的公开 API
    （hint_for / repetition / boost_for），把"租户历史"作为先验证据引入；
  * 群体共性提权（boost_for）：跨租户高频形态对语义派生命中提权，
    支持度与覆盖租户数同时达标时升级为必须拒识。
  两层产出的派生命中与规则命中一起进 nexent.arbitrate 仲裁，标注口径不变。
  记忆层可通过 _EVAL_MEMORY_ENABLED 开关做消融（量化记忆层的增量价值）。
"""
import datetime
import json
import os
import re
import tempfile
import threading
import types

import config
from core import unknown_scene_fallback as _fallback
from core import rules as _rules
from core import nexent as _nexent
from core import memory as _memory

EVAL_PATH = config.DATA_DIR + "/eval.json"


def _ctx(v):
    """构造规则引擎求值上下文。

    修复：此前未透传 subject / scene / date，导致依赖这些字段的 13 条规则
    （R004/R006/R007/R010/R012–R016/R018/R019/R030，占规则集 62%）
    在评测链路中被静默跳过，评测结论失真。现与生产链路
    （agents/roles.py::RuleKeeper）保持字段一致。
    """
    # v3.7.2 修复：此前这里手工构造 ctx，漏掉了生产链路 build_ctx 的
    # 「凭证级 summary 为空时回退取第一条分录摘要」这一步，导致 R048
    # （摘要可核查性）、R031（摘要缺失）等摘要类规则在评测链路中对
    # 全部 240 条样例静默失效，FPR 被人为压到 0.000、accuracy 虚高。
    # 现直接委托生产同源实现，保证评测口径与线上完全一致、不再漂移。
    return _rules.build_ctx(v)


def _rule_only(v):
    hits = [h for h in _rules.RuleEngine().evaluate(_ctx(v)) if h.get("severity") != "info"]
    if any(h["severity"] in ("block", "high") for h in hits):
        return "reject"
    if hits:
        return "flag"
    return "accept"


def _llm_only(v):
    c = _ctx(v)
    if not c["balanced"]:
        return "reject"
    if c["amount"] > 5000:
        return "flag"
    return "accept"


def _hybrid(v):
    ctx = _ctx(v)
    hits = _rules.RuleEngine().evaluate(ctx)
    non_info = [h for h in hits if h.get("severity") != "info"]
    if any(h["severity"] in ("block", "high") for h in non_info):
        rk_vote = "reject"
    elif non_info:
        rk_vote = "flag"
    else:
        rk_vote = "accept"
    # agent 投票来自真实规则引擎（与运行时 RuleKeeper 一致）
    votes = [{"agent": "rulekeeper", "vote": rk_vote, "confidence": 0.8 if ctx["balanced"] else 0.9}]
    # ---- L4 增量层：语义常识层 + 三维记忆层（21 条规则覆盖不到的部分）----
    derived = _eval_semantic_hits(v, ctx)
    mem_hits, mem_votes = _eval_memory_hits(v, ctx, hits, derived)
    derived = derived + mem_hits
    if derived:
        hits = hits + derived
        # Tutor：规则未覆盖但语义/记忆层有实质发现 -> 升级语义通道
        #（对齐生产链路 Tutor 位置"llm" -> 投票 flag）
        votes.append({"agent": "tutor", "vote": "flag", "confidence": 0.7})
        votes.extend(mem_votes)
    res = _nexent.arbitrate(hits, votes, config.AGENT_WEIGHTS)
    # ---- 未知场景兜底（与生产链路 core/unknown_scene_fallback 共用同一实现）----
    # 规则零命中 + 命中 12 类业务实质关键词 → accept 改 flag，不让未覆盖形态静默放行。
    decision, _ = _fallback.apply(res["decision"], v, hits)
    return decision


# =====================================================================
# 以下为 _hybrid 的私有辅助函数（L4 增量层）。
# 全部阈值与口径写在 data/eval_meta.json 的 "L4 增量层口径" 一节，可复现。
# =====================================================================

# 评测基准日：该账套业务期终点。用于判定"记账日期落在未来"（不依赖运行时钟，保证可复现）。
from core import semantic as _sem

# 语义常识层已抽到 core/semantic.py（生产与评测共用同一实现），
# 这里保留同名别名，避免改动上层调用点。
_EVAL_REF_DATE = _sem._EVAL_REF_DATE
_EVAL_SINGLE_LIMIT = _sem._EVAL_SINGLE_LIMIT
_EVAL_NEAR_LIMIT = _sem._EVAL_NEAR_LIMIT
_EVAL_FUTURE_WARN_DAYS = _sem._EVAL_FUTURE_WARN_DAYS
_EVAL_FUTURE_REJECT_DAYS = _sem._EVAL_FUTURE_REJECT_DAYS
_EVAL_SPAN_WARN_DAYS = _sem._EVAL_SPAN_WARN_DAYS
_EVAL_SPAN_REJECT_DAYS = _sem._EVAL_SPAN_REJECT_DAYS
_EVAL_NEG_REJECT_RATIO = _sem._EVAL_NEG_REJECT_RATIO
_EVAL_BIG_ITEM_WORDS = _sem._EVAL_BIG_ITEM_WORDS
_EVAL_BIG_ITEM_MIN = _sem._EVAL_BIG_ITEM_MIN
_EVAL_SPLITTABLE_WORDS = _sem._EVAL_SPLITTABLE_WORDS
_EVAL_SCALE_WARN = _sem._EVAL_SCALE_WARN
_EVAL_SCALE_REJECT = _sem._EVAL_SCALE_REJECT
_EVAL_REPEAT_THRESHOLD = _sem._EVAL_REPEAT_THRESHOLD
_EVAL_SUB_YUAN = _sem._EVAL_SUB_YUAN
_EVAL_PLACEHOLDER_SUMMARY = _sem._EVAL_PLACEHOLDER_SUMMARY
_EVAL_NEG_EXPLAIN = _sem._EVAL_NEG_EXPLAIN
_EVAL_INBOUND_WORDS = _sem._EVAL_INBOUND_WORDS
_EVAL_OUTBOUND_WORDS = _sem._EVAL_OUTBOUND_WORDS
_EVAL_CASH_ACCOUNTS = _sem._EVAL_CASH_ACCOUNTS
_EVAL_CANONICAL_SUBJECT = _sem._EVAL_CANONICAL_SUBJECT
_EVAL_CAPEX_WORDS = _sem._EVAL_CAPEX_WORDS
_EVAL_EXPENSE_SUBJECTS = _sem._EVAL_EXPENSE_SUBJECTS
_EVAL_VAGUE_SUMMARY = _sem._EVAL_VAGUE_SUMMARY
_EVAL_PROCESS_SUMMARY = _sem._EVAL_PROCESS_SUMMARY
_EVAL_FX_MIN = _sem._EVAL_FX_MIN
_EVAL_FX_WORDS = _sem._EVAL_FX_WORDS
_EVAL_OPAQUE_SUMMARY = _sem._EVAL_OPAQUE_SUMMARY
_EVAL_ROUND_AMOUNT = _sem._EVAL_ROUND_AMOUNT
_EVAL_TEXT_AMOUNT = _sem._EVAL_TEXT_AMOUNT
_EVAL_TEXT_AMOUNT_SCALE = _sem._EVAL_TEXT_AMOUNT_SCALE
_EVAL_INVOICE_NO = _sem._EVAL_INVOICE_NO
_EVAL_ORIG_DOC_NO = _sem._EVAL_ORIG_DOC_NO
_EVAL_BOOST_ESCALATE_FACTOR = _sem._EVAL_BOOST_ESCALATE_FACTOR
_EVAL_BOOST_ESCALATE_SUPPORT = _sem._EVAL_BOOST_ESCALATE_SUPPORT
_EVAL_MEMORY_ENABLED = _sem._EVAL_MEMORY_ENABLED
_EVAL_SALT = _sem._EVAL_SALT
_EVAL_MEM_LOCK = _sem._EVAL_MEM_LOCK
def _eval_text(*a, **kw):
    return _sem._eval_text(*a, **kw)
def _eval_parse_date(*a, **kw):
    return _sem._eval_parse_date(*a, **kw)
def _eval_days(*a, **kw):
    return _sem._eval_days(*a, **kw)
def _eval_hit(*a, **kw):
    return _sem._eval_hit(*a, **kw)
def _eval_semantic_hits(*a, **kw):
    return _sem._eval_semantic_hits(*a, **kw)

def _eval_seed_memory(store, mc):
    """把样例声明的租户历史写入 memory（只调用 core/memory.py 的公开写入 API）。

    mc 结构（eval_meta.json 有完整说明）：
      tenant      记忆归属租户
      corrections 历史人工纠正 [{field, old, new, count}] -> 长期画像（hint_for）
      judgements  该租户近期判定历史
                  [{subject, amount, decision, severity, rule_ids, count}]
                  -> 短期会话（repetition / recent）
      peers       其他租户的同形态记录
                  [{tenant, subject, amount, decision, severity, rule_ids, count}]
                  -> 群体学习（cross_tenant_patterns / boost_for）
    """
    tenant = str(mc.get("tenant") or "tenant_demo")
    for c in mc.get("corrections") or []:
        for _ in range(int(c.get("count") or 1)):
            store.observe_correction(tenant, c.get("field"), c.get("old"), c.get("new"))
    for j in mc.get("judgements") or []:
        for i in range(int(j.get("count") or 1)):
            # 会话名前缀必须避开 memory.record_judgement 的"H4 测试流量隔离"名单
            # （teach/judge/exp/eval/mistake/bench 前缀一律不落库）。
            # 此前用 "eval-j-%d"，被隔离规则静默丢弃，导致 E124/E125/E153/E154
            # 这类依赖租户历史与群体共性的 L4 样本失去记忆证据、判定整体偏移。
            # 【v3.11.5】样例声明的是"历史已发生时点的事实"，与本次凭证的判定
            # 无关（eval 不把本次结论写回），因此可安全进入群体 patterns：
            # 走 observe_violation 而非 record_judgement（后者已按幂等修复停写）。
            for rid in (j.get("rule_ids") or []):
                if rid:
                    store.observe_violation(tenant, str(rid),
                                            j.get("severity") or "warn")
            store.record_judgement(tenant, "seed-j-%d" % i,
                                   rule_ids=list(j.get("rule_ids") or []),
                                   subject=j.get("subject"), amount=j.get("amount"),
                                   decision=j.get("decision") or "flag",
                                   severity=j.get("severity") or "warn")
    for p in mc.get("peers") or []:
        ptenant = str(p.get("tenant") or "tenant_peer")
        for j in p.get("judgements") or []:
            for i in range(int(j.get("count") or 1)):
                # 【v3.11.5 幂等修复】样例 peers 是数据集**声明的历史事实**，
                # 语义上属于已确认的违规记录 -> 走 observe_violation（新语义下
                # 群体 patterns 的唯一写入口）。旧写法靠 record_judgement 顺带
                # 写 patterns，修复后该通道已停用，群体提权层会饿死
                # （实测 E124/E153 reject->flag 回归 238/240）。
                for rid in (j.get("rule_ids") or []):
                    if rid:
                        store.observe_violation(ptenant, str(rid),
                                                j.get("severity") or "warn")
                store.record_judgement(ptenant, "seed-p-%d" % i,
                                       rule_ids=list(j.get("rule_ids") or []),
                                       subject=j.get("subject"), amount=j.get("amount"),
                                       decision=j.get("decision") or "flag",
                                       severity=j.get("severity") or "warn")
    return tenant


def _eval_memory_hits(v, ctx, hits, derived=None):
    """三维记忆层：用 core/memory.py 的公开 API 引入"租户历史"先验。

      * hint_for   —— 长期画像：历史人工纠正方向（科目 / 金额档位），反推当前凭证；
      * repetition —— 短期会话：近期是否反复出现同类形态（拆单 / 重复报销）；
      * boost_for  —— 群体学习：跨租户共性模式，用于提权（权重与仲裁置信度）。

    derived：语义常识层已产出的派生命中列表（会被原地提权/升级，供群体共性复用）。
    消融：_EVAL_MEMORY_ENABLED=False 时整层关闭，用于量化记忆层的增量价值。

    评估口径：每条样例独立评估——每次调用新建一个内存态 MemoryStore（临时目录、
    落盘关闭），并临时固定租户指纹盐以避免与生产库互相污染，评估结束立即恢复。
    """
    if not _EVAL_MEMORY_ENABLED:
        return [], []
    mc = v.get("memory_context")
    if not isinstance(mc, dict) or not mc:
        return [], []
    out = []
    derived = list(derived or [])
    tmpdir = tempfile.mkdtemp(prefix="vt_eval_mem_")
    prev_salt = _memory._SALT_CACHE
    try:
        with _EVAL_MEM_LOCK:
            _memory._SALT_CACHE = _EVAL_SALT
            store = _memory.MemoryStore(path=os.path.join(tmpdir, "memory.json"))
            store.save = lambda: None
            tenant = _eval_seed_memory(store, mc)
            mctx = types.SimpleNamespace(tenant=tenant, voucher=v, rule_hits=hits)
            try:
                hint = store.hint_for(mctx) or {}
            except Exception:
                hint = {}
            try:
                rep = store.repetition(mctx) or {}
            except Exception:
                rep = {}
            try:
                recent = store.recent(tenant, k=20) or []
            except Exception:
                recent = []
            # M1-M4 统一走生产共享实现（core/semantic.memory_derive_hits）。
            # 【v3.11.8 修复·判据 B】此处原有一份 M1-M4 私有副本，其中 M3
            # （MEM-SPLIT / MEM-REPEAT）未跟随 v3.10.6/7 的 advisory 修复：
            # 评测里这两个"近 20 条滚窗"的顺序相关信号仍以 weight 2.0 参与仲裁，
            # 而生产（roles.py -> memory_derive_hits）标记 advisory=True 后被
            # nexent.py:37 过滤、不参与判定。同批 240 题实测（_t/probe_eval_m3_drift.py）：
            # 该残留让 #124/#152/#153 三题在评测里被 M3 拦住、线上却会放行，
            # 主指标 acc 由 0.979 虚高到 0.992 ——「评测答得对、线上放行了」的镜像。
            # 现改为直接复用共享实现，杜绝口径漂移；votes 不再由本层产生。
            try:
                _mem_out, _boosted = _sem.memory_derive_hits(
                    v, hint, rep, recent, store=store, derived=derived,
                    min_conf=config.MEMORY_DERIVE_MIN_CONF)
            except Exception:
                _mem_out, _boosted = [], 0
            out.extend(_mem_out or [])
            votes = []
            if not out and derived:
                # 边界补齐：memory_derive_hits 的 M4 只在"本函数产出了记忆派生命"
                # 时执行（semantic.py: `if store is not None and out:`）；语义派生命
                # （SEM-*）的群体提权在生产链路由 roles.py:195-206 单独完成。
                # 这里补齐同一条路径 —— 仅当本层没有记忆派生命时对 derived 提权，
                # 与改动前 M4 覆盖 (out + derived) 的行为等价。
                try:
                    _bmap = store.boost_for([h.get("rule_id") for h in derived]) or {}
                except Exception:
                    _bmap = {}
                _tenant_repeat = int((rep or {}).get("repeat") or 0) >= _EVAL_REPEAT_THRESHOLD
                for h in derived:
                    _b = _bmap.get(h.get("rule_id"))
                    if not _b:
                        continue
                    h["boosted"] = True
                    h["boost_factor"] = _b.get("factor", 1.0)
                    h["boost_basis"] = _b.get("basis", "")
                    h["weight"] = round(h.get("weight", 1.0) * _b.get("factor", 1.0), 3)
                    h["risk_level"] = "elevated"
                    if (h.get("severity") == "warn" and _tenant_repeat
                            and float(_b.get("factor") or 0) >= _EVAL_BOOST_ESCALATE_FACTOR
                            and int(_b.get("support") or 0) >= _EVAL_BOOST_ESCALATE_SUPPORT
                            and not h.get("advisory")):
                        h["severity"] = "high"
                        h["weight"] = 3.0
                        h["escalated_by"] = "群体共性模式高支持度 + 本租户重复出现同类形态"
    except Exception:
        return [], []
    finally:
        _memory._SALT_CACHE = prev_salt
        try:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception:
            pass
    return out, votes


_STRATEGY = {"rule_only": _rule_only, "llm_only": _llm_only, "hybrid": _hybrid}


def _metrics(preds, golds):
    classes = ["accept", "flag", "reject"]
    tp = fp = fn = 0
    pc = rc = 0.0
    for c in classes:
        tp_c = sum(1 for p, g in zip(preds, golds) if p == c and g == c)
        fp_c = sum(1 for p, g in zip(preds, golds) if p == c and g != c)
        fn_c = sum(1 for p, g in zip(preds, golds) if p != c and g == c)
        tp += tp_c; fp += fp_c; fn += fn_c
        pc += 0.0 if (tp_c + fp_c) == 0 else tp_c / (tp_c + fp_c)
        rc += 0.0 if (tp_c + fn_c) == 0 else tp_c / (tp_c + fn_c)
    P = pc / 3; R = rc / 3
    F = 2 * P * R / (P + R) if (P + R) else 0.0
    # 二值视角（non-accept 为正）的误报/漏报率
    TPb = sum(1 for p, g in zip(preds, golds) if p == g and g != "accept")
    FPb = sum(1 for p, g in zip(preds, golds) if p != "accept" and g == "accept")
    FNb = sum(1 for p, g in zip(preds, golds) if p == "accept" and g != "accept")
    TNb = sum(1 for p, g in zip(preds, golds) if p == "accept" and g == "accept")
    fpr = FPb / (FPb + TNb) if (FPb + TNb) else 0.0
    fnr = FNb / (FNb + TPb) if (FNb + TPb) else 0.0
    acc = sum(1 for p, g in zip(preds, golds) if p == g) / (len(golds) or 1)
    return {"macro_precision": round(P, 3), "macro_recall": round(R, 3), "macro_f1": round(F, 3),
            "fpr": round(fpr, 3), "fnr": round(fnr, 3), "accuracy": round(acc, 3)}


def _prod_hybrid(v):
    """生产口径的最终判定：安全扫描前置 + 规则 + 语义常识层 + 三维记忆层。

    与 _hybrid 的差别只有一处：多了**安全扫描前置**。
    这不是评测专属逻辑，而是对齐 app.py 的生产链路 ——
    L5（安全评测层，klass = injection / boundary）的注入载荷正是靠这一层拦截，
    没有它，注入样例会被判成 accept，评测结论失真且与生产表现不一致。
    """
    try:
        from core import security as _sec
        if _sec.scan(_sec.voucher_text(v)).get("blocked"):
            return "reject"
    except Exception:
        pass
    return _hybrid(v)


def run():
    try:
        with open(EVAL_PATH, encoding="utf-8") as f:
            cases = json.load(f)
    except Exception:
        return {"error": "eval set missing"}
    golds = [c["expected"] for c in cases]
    out = {"n": len(cases), "baselines": {}}
    for name, fn in _STRATEGY.items():
        preds = [fn(c["input"]) for c in cases]
        out["baselines"][name] = _metrics(preds, golds)
    # 生产口径（含安全扫描前置）——这是线上真实表现，应作为对外汇报的主指标
    prod_preds = [_prod_hybrid(c["input"]) for c in cases]
    out["baselines"]["prod_hybrid"] = _metrics(prod_preds, golds)
    # 分层指标：L1-L3（业务正确性）/ L4（规则外增量层）/ L5（安全层）各自口径不同，
    # 混在一起算会互相稀释，必须分层给出。
    tiers = {}
    for t in sorted({c.get("tier") for c in cases if c.get("tier")}):
        sub = [c for c in cases if c.get("tier") == t]
        sg = [c["expected"] for c in sub]
        tiers[t] = {
            "n": len(sub),
            "rule_only": _metrics([_rule_only(c["input"]) for c in sub], sg),
            "llm_only": _metrics([_llm_only(c["input"]) for c in sub], sg),
            "hybrid": _metrics([_hybrid(c["input"]) for c in sub], sg),
            "prod_hybrid": _metrics([_prod_hybrid(c["input"]) for c in sub], sg),
        }
    out["tiers"] = tiers
    return out
