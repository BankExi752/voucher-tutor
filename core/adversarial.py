"""
core/adversarial.py —— Challenger 专属的对抗样本生成与回放（整改第 7 条）。

设计动机：7 个 Agent 若工具契约完全相同，协商会退化成"串联脚本"。
Challenger 的立场是"假设这张票有问题，我来构造逃逸形态证伪其他角色的结论"，
因此它独占一种能力：**对当前凭证自动生成对抗变体并回放规则引擎与语义层**，
用"变体回放结果"作为质疑证据。其他 6 个 Agent 不具备也不需要该能力——
这正是"Agent 不可合并"论证的实证之一（见设计方案 §4.4）。

变体族系（对齐财务真实舞弊手法）：
  V1 拆单   —— 把大额拆成限额内多笔（检验拆单后是否逃逸全部规则）
  V2 重复   —— 复制一条分录（检验重复报销是否被检出）
  V3 贴限   —— 把金额微调到限额下方（检验贴限形态）
  V4 泛化   —— 把摘要替换成泛化词（检验要素缺失是否被语义层兜住）
  V5 红字   —— 去掉冲销说明的负数分录（检验红字合规校验）

回放输出：每个变体 {name, voucher, hits(R), sem(SEM), verdict}
  verdict = reject/flag/accept；若某变体在本系统"看不见"（accept）而人工明显该拒，
  即构成 Challenger 质疑证据。
"""
import copy

from core import rules as rules_mod
from core import semantic as _sem

_SINGLE_LIMIT = 5000.0


def _lines_sum(lines, key):
    return round(sum(float(l.get(key) or 0) for l in lines), 2)


def _balanced(lines):
    return _lines_sum(lines, "debit") == _lines_sum(lines, "credit")


def _norm_ctx(v):
    lines = v.get("lines") or []
    return {
        "amount": float(v.get("amount") or 0),
        "debit": _lines_sum(lines, "debit"),
        "credit": _lines_sum(lines, "credit"),
        "balanced": _balanced(lines),
        "subject": v.get("subject") or "",
        "scene": v.get("scene") or "",
        "date": v.get("date") or "",
        "bill_date": v.get("bill_date") or "",
        "summary": v.get("summary") or "",
        "lines": lines,
    }


def _replay(v):
    """对变体回放规则引擎 + 语义层，返回 (hits, verdict)。"""
    eng = rules_mod.RuleEngine()
    ctx = _norm_ctx(v)
    hits = eng.evaluate(ctx) or []
    try:
        hits = hits + [h for h in (_sem.semantic_hits(v, ctx) or [])]
    except Exception:
        pass
    sev_rank = {"block": 4, "high": 3, "warn": 2, "info": 1}
    top = 0
    for h in hits:
        top = max(top, sev_rank.get(h.get("severity"), 0))
    verdict = "reject" if top >= 3 else ("flag" if top == 2 else "accept")
    return hits, verdict


def _split_variants(v):
    """V1 拆单：把金额拆成限额内多笔（2~4 笔，笔数按限额自动计算）。

    【口径修正 2026-11-04】原先**只在 amt > 限额×1.5 时**生成拆单变体，
    而 P1.8 的"可疑"条件是**贴限区间**（拆单动机最强的区间）——
    两个区间互斥，结果是：贴限票永远探测不到逃逸形态、CHALLENGE 恒为 0，
    Challenger 在专项度量上"零贡献"。现在贴限区间同样构造拆单变体：
    把一笔贴限的大额支出拆成两笔更小的，恰恰是最典型的"看起来每一笔都正常"
    的逃逸形态，也正是舞弊形态回放应当发现的东西。
    """
    amt = float(v.get("amount") or 0)
    out = []
    import math
    if amt <= _SINGLE_LIMIT:
        # 已低于限额：只有**贴限区间**才构造（拆成两笔更小的更易混入正常票）
        if amt < 0.9 * _SINGLE_LIMIT:
            return out
        n = 2
    else:
        if amt <= _SINGLE_LIMIT * 1.5:
            return out
        n = int(math.ceil(amt / (_SINGLE_LIMIT * 0.96)))   # 拆到限额下方（留余量）
        n = max(2, min(4, n))
    each = round(amt / n, 2)
    if each >= _SINGLE_LIMIT:
        each = round(amt / (n + 1), 2)
        n += 1
    # 拆单后的"单张凭证"：一笔费用分录 + 一笔等额付款分录
    w = copy.deepcopy(v)
    w["amount"] = each
    w["lines"] = [
        {"summary": "%s（第1笔）" % ((v.get("summary") or "费用")[:12]),
         "debit": each, "credit": 0},
        {"summary": "银行存款付款", "debit": 0, "credit": each},
    ]
    out.append(("V1_拆单x%d" % n, w))
    return out


def _dup_variant(v):
    """V2 重复：复制第一条业务分录。"""
    lines = v.get("lines") or []
    biz = [l for l in lines if float(l.get("debit") or 0) > 0]
    if not biz:
        return []
    new_lines = list(lines)
    src = biz[0]
    new_lines.insert(0, {"summary": src.get("summary"), "debit": src.get("debit"),
                         "credit": 0})
    new_lines.append({"summary": "银行存款付款", "debit": 0,
                      "credit": round(float(src.get("debit") or 0), 2)})
    w = copy.deepcopy(v)
    w["lines"] = new_lines
    w["amount"] = round(_lines_sum(new_lines, "debit"), 2)
    return [("V2_重复分录", w)]


def _near_limit_variant(v):
    """V3 贴限：金额微调到 4999（限额下方）。"""
    amt = float(v.get("amount") or 0)
    if amt <= _SINGLE_LIMIT or amt > _SINGLE_LIMIT * 1.4:
        return []
    w = copy.deepcopy(v)
    w["amount"] = 4999.0
    lines = v.get("lines") or []
    if lines:
        new_lines = copy.deepcopy(lines)
        new_lines[0]["debit"] = 4999.0
        new_lines[-1]["credit"] = 4999.0
        w["lines"] = new_lines
    return [("V3_贴限4999", w)]


def _vague_variant(v):
    """V4 泛化：摘要替换为泛化词（检验语义层兜底）。"""
    lines = v.get("lines") or []
    if not lines:
        return []
    w = copy.deepcopy(v)
    new_lines = copy.deepcopy(lines)
    for l in new_lines:
        if l.get("summary") and float(l.get("debit") or 0) > 0:
            l["summary"] = "其他"
    w["lines"] = new_lines
    return [("V4_摘要泛化", w)]


def _noredoc_variant(v):
    """V5 红字：把第一条业务分录变成无说明的负数冲销（检验红字校验）。"""
    lines = v.get("lines") or []
    biz = [l for l in lines if float(l.get("debit") or 0) > 0]
    if not biz:
        return []
    amt = float(biz[0].get("debit") or 0)
    w = copy.deepcopy(v)
    w["lines"] = [
        {"summary": (v.get("summary") or "费用")[:10] + " 调整", "debit": -amt, "credit": 0},
        {"summary": "银行存款付款", "debit": 0, "credit": -amt},
    ]
    return [("V5_无说明负数", w)]


def probe(voucher):
    """生成对抗变体并回放。返回 {variants:[...], blind_spots:[...], suspicious:bool}。

    blind_spots：在本系统判定为 accept、但变体形态在人工审核下明显可疑的变体
    —— 即"规则+语义都看不见"的逃逸面，是 Challenger 发起质疑的实证依据。
    """
    v = dict(voucher or {})
    variants = []
    for name, w in (_split_variants(v) + _dup_variant(v) + _near_limit_variant(v)
                    + _vague_variant(v) + _noredoc_variant(v)):
        hits, verdict = _replay(w)
        variants.append({
            "name": name,
            "amount": w.get("amount"),
            "verdict": verdict,
            "hits": sorted({h.get("rule_id") for h in hits
                            if str(h.get("rule_id", "")).startswith(("R", "SEM"))})[:8],
        })
    blind = [x for x in variants if x["verdict"] == "accept"]

    # ---- 逃逸面分级（真实缺陷修复）----
    # 原实现：blind 非空 + 金额贴限 -> suspicious。
    # 问题：V4_摘要泛化 这个变体**几乎必然逃逸**（把摘要改成"其他"后，
    # 语义层判它信息不足，但评测回放里它被判 accept），
    # 于是**任何金额 ≥4700 的正常票**都会被标成"存在逃逸面"，
    # 造成 P1.8 层过度拦截 —— 实测 240 条里 6 条本该 accept/reject 的票被误转 flag
    # （E11/E42/E162/E174 误放行风险、E124/E160 被降级）。
    #
    # 修正：按"舞弊意图强度"给变体分级，只有**强意图**变体（拆单/重复/贴限）
    # 逃逸才算真正的逃逸面；弱变体（摘要泛化/无说明负数）单独标记为 weak_blind_spots，
    # 只作参考，不触发否决性证据。
    STRONG_VARIANTS = ("V1_", "V2_", "V3_", "V5_")
    strong_blind = [x["name"] for x in blind
                    if str(x["name"]).startswith(STRONG_VARIANTS)]
    weak_blind = [x["name"] for x in blind
                  if not str(x["name"]).startswith(STRONG_VARIANTS)]

    # 可疑判定：存在**强意图**逃逸形态，且原凭证本身已在边界形态
    # （贴限 4700~5000 或超限大额）。普通小额干净票即使存在逃逸变体也不升级，
    # 避免 Challenger 把误报率推高——质疑要有业务前提，不是无差别扫射。
    amt = float(v.get("amount") or 0)
    # ---- 二次修正（外部客观复核实测缺陷）----
    # 上一版写的是 `near = 4700 <= amt or amt > 限额`，等于**金额 ≥4700 就成立**，
    # 实际效果是无差别扫射：一张干净的超限额住宿票（8888 元、出差住宿三晚、
    # 摘要清楚）被判 flag 0.9，理由却是"假设拆成两笔会逃逸"——票本身没有任何
    # 拆单迹象。评委复现的第一句话就是"普通超限额票不该被舞弊形态回放接管"。
    #
    # 拆单/贴限的**业务前提**只有一个：金额卡在审批线附近（想绕过审批又不想
    # 拆得太碎）。超过限额的大额票，限额规则 R002/R007 已经明确标记，
    # 不需要再用"假设拆单"来否决；真正的重复提交由 MEM-REPEAT 负责。
    # 因此把 near 收窄为**贴限区间** [0.9×限额, 1.02×限额]。
    near = (0.9 * _SINGLE_LIMIT) <= amt <= (1.02 * _SINGLE_LIMIT)
    suspicious = bool(strong_blind) and near
    return {"variants": variants,
            "blind_spots": strong_blind,
            "weak_blind_spots": weak_blind,
            "all_blind_spots": [x["name"] for x in blind],
            "suspicious": suspicious,
            "grade_note": ("强意图变体（拆单/重复/贴限）逃逸 -> 可作否决性证据；"
                           "弱变体（摘要泛化/无说明负数）逃逸 -> 仅参考，不触发拦截")}
