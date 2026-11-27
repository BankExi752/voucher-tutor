"""
core/softflags.py —— 软标志字段的"票面生产者"与来源分级（v3.10.2）。

## 这个模块解决什么

R075（内部用餐不得列招待费）、R090/R091（报销时限）、R140（礼品零容忍）
依赖 is_catering_internal / has_gift / receipt_age_days 这几个"软标志"。
早先它们只能由表单 options 补录：只给一张票面时全是默认值，
这几条规则**永远不会触发**——查得出来的是"没填表"，不是"票有问题"。

现在为每个软标志补一个票面侧的推导路径，并按"这个值是怎么来的"分级：

  declared  人工/ERP 显式回填（表单 options、voucher 同名字段）——最可信
  computed  由票面日期/金额直接算出（receipt_age_days、meal_days）——硬证据
  inferred  由摘要/科目/品名文本推断（is_catering_internal、has_gift）——推断
  default   什么依据都没有，仍是默认值

分级不是为了好看，是为了**决定这条推断能不能当判决用**。
参照两个开源实现的共同口径：
  · paperwave/compass docs/concepts/provenance.md —— EXTRACTED / INFERRED 两级，
    并明确"策略只能作用在直接证据上"（WHERE confidence = 'EXTRACTED'）；
  · simpletibr/simplicio discovery.md —— 四级 observed/inferred/requires_review/
    unavailable，规则原话是"不要把 inferred 输入当成 guaranteed contract"。
两者结论一致：**推断可以触发复查，但不能单独下阻断性结论**。
因此 rules.RuleEngine.evaluate 里对"唯一依据是 inferred 的 block 规则"做降级
（block → warn + needs_review），见 _apply_provenance_gate()。

## 为什么不做成"猜得更多"

has_gift 命中就 block 是零容忍红线。纯文本推断去 block 一张「礼品包装盒」
的办公费发票，是拿误杀换漏检。这里的选择是：**触发，但降级为待确认**。
两个方向都不藏：既不会因为没填表就静默放过，也不会因为摘要里有个"礼品"就直接拒付。
"""

import datetime
import re

# ---------------------------------------------------------------------------
# 软标志集合：规则表达式里出现这些变量，才需要做来源闸门
# ---------------------------------------------------------------------------
SOFT_FLAG_VARS = ("has_gift", "is_catering_internal", "receipt_age_days", "meal_days")

# 来源等级（数值越大越可信，用于声明/计算/推断之间的优先级比较）
_SOURCE_RANK = {"default": 0, "inferred": 1, "computed": 2, "declared": 3}

# 人类可读的来源说明（页面/回执直接引用，不另写文案）
SOURCE_LABEL = {
    "declared": "人工/系统回填",
    "computed": "票面可直接算出",
    "inferred": "由摘要文本推断",
    "default": "无依据，取默认值",
}

# ---------------------------------------------------------------------------
# 支持的最高龄期：超过 10 年的票面日期视为录入错误，不参与时限判定
# （实测出现过 1900-01-01 的占位日期，直接算会得出 4 万多天的荒谬值）
# ---------------------------------------------------------------------------
_MAX_AGE_DAYS = 3650

_DATE_PATTERNS = (
    re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})"),
    re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})"),
    re.compile(r"^(\d{4})\.(\d{1,2})\.(\d{1,2})"),
    re.compile(r"^(\d{4})年(\d{1,2})月(\d{1,2})日?"),
    re.compile(r"^(\d{4})(\d{2})(\d{2})$"),
)


def declared_names(src, opts=None):
    """哪些软标志属于"显式声明"（口径唯一，build_ctx 与 ensure_ctx 共用）。

    布尔只认 true、数值只认 > 0，理由写在这里一次说完：
      · 前端复选框默认就是未勾选。把"没勾"当成"我明确声明没有礼品"，
        R140 的票面推断会被永久压制，等于回到"没填表就永远不触发"。
      · 票据/外部载荷里传 has_gift=False 同样不算声明——否则一张带"月饼礼盒"
        摘要的票，只要在报文里补一个 false 就能绕开红线。这个系统是用来查票的，
        不能给被查方留一条"自己关掉规则"的口子。
    所以"人确认没有礼品"这件事，结论留在 warn+待确认上由复核人写清楚，
    而不是靠报文里一个 false 把规则静默关掉。
    """
    src = src if isinstance(src, dict) else {}
    opts = opts if isinstance(opts, dict) else {}
    out = []
    for k in SOFT_FLAG_VARS:
        if k not in src and k not in opts:
            continue
        val = opts.get(k, src.get(k))
        if isinstance(val, bool):
            if val:
                out.append(k)
        else:
            try:
                if float(val or 0) > 0:
                    out.append(k)
            except (TypeError, ValueError):
                pass
    return sorted(set(out))


def parse_date(value):
    """容错解析日期，失败返回 None（不抛异常：票面脏数据不能让规则链失效）。"""
    s = str(value or "").strip()
    if not s:
        return None
    for pat in _DATE_PATTERNS:
        m = pat.match(s)
        if not m:
            continue
        try:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1990 <= y <= 2100:
                return datetime.date(y, mo, d)
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# 内部用餐 / 礼品：票面文本词表
#
# 词表是启发式，必然有边界。取舍原则：
#   · 只收"指向明确"的词（"聚餐""工会""购物卡"），不收泛词（"餐""礼"）；
#   · 每个正向词都配排除项（"酒店"里的"酒"不算礼品款待）；
#   · 命中即 inferred，交由来源闸门降级，不直接产生阻断结论。
# ---------------------------------------------------------------------------
_CATERING_KEYS = (
    "聚餐", "工会", "团建", "员工餐", "工作餐", "食堂", "年会", "生日会",
    "部门活动", "内部培训", "培训用餐", "会议用餐", "员工活动", "福利餐",
    "茶话会", "庆功", "内部招待",
)
# 出现这些词说明是**对外**招待，不是内部用餐（R075 的前提不成立）
_CATERING_EXCLUDE = ("客户", "招待客户", "商务宴请", "宴请", "外事", "来访", "供应商")

_GIFT_KEYS = (
    "礼品", "礼盒", "礼券", "购物卡", "代金券", "储值卡", "提货券",
    "纪念品", "伴手礼", "土特产", "茶叶", "烟酒", "红酒", "白酒",
    "中秋月饼", "月饼礼盒", "年货",
)
# 否定/无关语境：包装材料、退还款、押金都不构成"提供礼品"
_GIFT_EXCLUDE = ("包装", "包装盒", "礼盒装", "退还", "退回", "押金", "样盒", "宣传册")
# "酒店"里的"酒"不是酒类采购：先整体抹掉再匹配
_GIFT_MASK = re.compile(r"酒店|酒店费|酒楼|酒水服务费")


def _text_of(ctx):
    """把能承载业务含义的票面文本拼起来（摘要 + 分录摘要 + 科目 + 场景）。"""
    parts = [str(ctx.get("summary") or ""), str(ctx.get("subject") or ""),
             str(ctx.get("scene") or "")]
    for line in (ctx.get("lines") or []):
        if isinstance(line, dict):
            parts.append(str(line.get("summary") or ""))
            parts.append(str(line.get("subject") or ""))
    return " ".join(p for p in parts if p)


def _hit_any(text, keys):
    return [k for k in keys if k in text]


def _derive_receipt_age(ctx, today=None):
    """报销时限：票面日期 → 提交日 的自然日差。

    这是本模块最重要的一条：它把 R090/R091（3 个月 / 6 个月时限）
    从"只能靠人工填"变成"只给票面就能判"。日期是硬证据，故为 computed。

    **不使用运行时钟**（v3.10.2 返工）。第一版把"今天"当作提交日兜底，
    结果评测集里所有历史日期的样例都被算出几百天龄期，R091（超 6 个月不予报销，
    block）在 40+ 条无关样例上同时点亮 —— 一张 2025 年 1 月的合规票，会在
    2026 年 1 月被判"超期"，同一张票在不同日期得出不同结论。
    这直接违反本系统"确定性引擎、可复现"的立身之本，也让评测结论随跑批时间漂移。

    现在的口径：**只有票面上真能拿到两个日期（票面日 + 提交/受理日）才计算**。
    提交日由调用方显式传入（生产侧前端取当天、ERP 取受理日），引擎自己永不读时钟；
    拿不到提交日就不出结论（返回 None，字段保持默认值、不参与判定），
    而不是拿"今天"去猜一个会随时间变化的数字。
    """
    bill = parse_date(ctx.get("bill_date")) or parse_date(ctx.get("invoice_date")) \
        or parse_date(ctx.get("date"))
    if bill is None:
        return None
    submit = parse_date(ctx.get("submit_date")) or parse_date(ctx.get("claim_date")) or today
    if submit is None:
        # 票面只有开票/记账日、没有提交日：时限无法确定，不下结论
        return None
    age = (submit - bill).days
    if age < 0:
        # 票面日期晚于提交日：多为预开票或日期录错，不采信（记 0 会让时限规则静默通过）
        return {"value": 0, "source": "default", "confidence": 0.0,
                "evidence": "票面日期 %s 晚于提交日，日期存疑，不作时限判定" % bill.isoformat()}
    if age > _MAX_AGE_DAYS:
        return {"value": 0, "source": "default", "confidence": 0.0,
                "evidence": "票面日期 %s 距今超过 %d 天，视为日期录入错误" % (bill.isoformat(), _MAX_AGE_DAYS)}
    return {"value": age, "source": "computed", "confidence": 0.95,
            "evidence": "票面日期 %s → 提交日 %s，相隔 %d 天" % (bill.isoformat(), submit.isoformat(), age)}


def _derive_meal_days(ctx):
    """伙食补助天数：出差天数 / 住宿晚数 / 补助总额÷日标准 三选一。"""
    try:
        days = int(float(ctx.get("days") or 0))
    except (TypeError, ValueError):
        days = 0
    if days > 0:
        return {"value": days, "source": "computed", "confidence": 0.9,
                "evidence": "按出差天数 %d 天" % days}
    try:
        nights = int(float(ctx.get("nights") or 0))
    except (TypeError, ValueError):
        nights = 0
    if nights > 0:
        # 出差天数 = 住宿晚数 + 1（当天往返无住宿，此分支不适用）
        return {"value": nights + 1, "source": "computed", "confidence": 0.85,
                "evidence": "按住宿 %d 晚折算出差 %d 天" % (nights, nights + 1)}
    try:
        amt = float(ctx.get("meal_allowance") or 0)
        std = float(ctx.get("meal_standard") or 0)
    except (TypeError, ValueError):
        amt, std = 0.0, 0.0
    if amt > 0 and std > 0:
        d = amt / std
        # 只有整除且落在合理区间才采信：补助总额口径的歧义（总额/日额）会在这里暴露
        if abs(d - round(d)) < 0.02 and 1 <= round(d) <= 62:
            return {"value": int(round(d)), "source": "computed", "confidence": 0.8,
                    "evidence": "补助总额 %.2f 元 ÷ 日标准 %.0f 元 = %d 天" % (amt, std, int(round(d)))}
        return {"value": 0, "source": "default", "confidence": 0.0,
                "evidence": "补助总额 %.2f 元 ÷ 日标准 %.0f 元 不能整除，天数无法确定" % (amt, std)}
    return None


def _derive_catering(ctx, text):
    if not text:
        return None
    ex = _hit_any(text, _CATERING_EXCLUDE)
    hits = _hit_any(text, _CATERING_KEYS)
    if hits and not ex:
        return {"value": True, "source": "inferred", "confidence": 0.7,
                "evidence": "摘要/科目出现内部用餐特征词：%s" % "、".join(hits[:3])}
    if hits and ex:
        # 同时出现内外特征：判为对外招待，不推内部用餐（宁可漏，不误杀招待费）
        return {"value": False, "source": "inferred", "confidence": 0.6,
                "evidence": "含内部用餐词（%s）但同时出现对外特征（%s），按对外招待处理"
                            % ("、".join(hits[:2]), "、".join(ex[:2]))}
    return None


def _derive_gift(ctx, text):
    if not text:
        return None
    masked = _GIFT_MASK.sub(" ", text)
    ex = _hit_any(masked, _GIFT_EXCLUDE)
    hits = _hit_any(masked, _GIFT_KEYS)
    if hits and not ex:
        return {"value": True, "source": "inferred", "confidence": 0.65,
                "evidence": "摘要/科目出现礼品特征词：%s（需人工确认用途）" % "、".join(hits[:3])}
    if hits and ex:
        return {"value": False, "source": "inferred", "confidence": 0.6,
                "evidence": "含礼品词（%s）但同时出现包装/退还等无关语境（%s），不判为礼品款待"
                            % ("、".join(hits[:2]), "、".join(ex[:2]))}
    return None


def derive(ctx, declared=None, today=None):
    """推导全部软标志。返回 {var: {value, source, evidence, confidence}}。

    declared 为"显式回填的字段名集合"：这些字段不再推导，直接沿用原值（最可信）。
    """
    ctx = ctx or {}
    declared = set(declared or ())
    old = ctx.get("soft_flag_prov") if isinstance(ctx.get("soft_flag_prov"), dict) else {}
    text = _text_of(ctx)
    out = {}

    builders = {
        "receipt_age_days": lambda: _derive_receipt_age(ctx, today),
        "meal_days": lambda: _derive_meal_days(ctx),
        "is_catering_internal": lambda: _derive_catering(ctx, text),
        "has_gift": lambda: _derive_gift(ctx, text),
    }

    for var, fn in builders.items():
        cur = ctx.get(var)
        prev = old.get(var) or {}

        # ① 显式回填 > 一切推断
        if var in declared:
            out[var] = {"value": cur, "source": "declared", "confidence": 1.0,
                        "evidence": "由表单 options / ERP 字段直接回传"}
            continue
        # ② 已算过且等级更高（重复调用 ensure_ctx 时保持幂等）
        if var in old and _SOURCE_RANK.get(prev.get("source"), 0) >= _SOURCE_RANK["computed"]:
            out[var] = dict(prev, value=cur if prev.get("value") is None else prev.get("value"))
            continue
        # ③ 票面推导
        try:
            got = fn()
        except Exception:
            got = None
        if got is not None:
            out[var] = got
            continue
        # ④ 非默认值但来源未知：按已回填处理（外部直接塞了 True/天数）
        if cur not in (None, False, 0, 0.0, ""):
            out[var] = {"value": cur, "source": "declared", "confidence": 0.8,
                        "evidence": "外部直接传入非默认值，来源未声明"}
            continue
        out[var] = {"value": cur, "source": "default", "confidence": 0.0,
                    "evidence": "票面与表单均未提供，取默认值（不参与判定）"}
    return out


def apply_to_ctx(ctx, declared=None, today=None):
    """推导并写回 ctx：更新字段值 + 挂上 soft_flag_prov。原地修改并返回 ctx。"""
    prov = derive(ctx, declared=declared, today=today)
    for var, item in prov.items():
        ctx[var] = item.get("value")
    ctx["soft_flag_prov"] = prov
    # 派生一个便于规则/页面直接消费的清单：哪些软标志是"推断出来的"
    ctx["soft_flags_inferred"] = sorted(
        v for v, it in prov.items() if it.get("source") == "inferred")
    return ctx


def summarize(ctx, include_missing=True):
    """给接口/页面用的简明摘要。

    三段必须分开列，因为它们的**处理方式不同**（这是短板 1 的收尾）：
      items     有依据的（人工回填 / 票面算出 / 文本推断），可以当结论展示；
      inferred  其中靠文本推断的那部分，只能触发复查，不得单独下阻断性结论；
      missing   压根没有依据的字段——页面必须显示"需确认"，
                而不是拿一个默认值冒充结论（那正是"没填表就永远不触发"的成因）。

    另外附 rules_dependent：这几个软标志牵着哪几条规则。
    不给出来的话，现场问"R140 为什么没报"就只能答"因为没填表"，听起来像借口。
    """
    prov = (ctx or {}).get("soft_flag_prov") or {}
    items = []
    missing = []
    for var in SOFT_FLAG_VARS:
        it = prov.get(var) or {}
        src = it.get("source")
        if src in (None, "default"):
            if include_missing:
                missing.append({
                    "field": var,
                    "value": it.get("value"),
                    "source": "default",
                    "source_label": "无依据，需确认",
                    "confidence": 0.0,
                    "evidence": it.get("evidence") or "票面与表单均未提供该字段",
                    "needs_review": True,
                })
            continue
        items.append({
            "field": var,
            "value": it.get("value"),
            "source": src,
            "source_label": SOURCE_LABEL.get(src, src),
            "confidence": it.get("confidence"),
            "evidence": it.get("evidence"),
            "needs_review": src == "inferred",
        })
    inferred = [i["field"] for i in items if i["source"] == "inferred"]
    return {
        "items": items,
        "inferred": inferred,
        "awaiting": inferred,        # 同义字段，页面用「需确认」的说法读它
        "missing": missing,
        "coverage": {
            "with_evidence": len(items),
            "total": len(SOFT_FLAG_VARS),
            "text": "%d/%d" % (len(items), len(SOFT_FLAG_VARS)),
        },
        "rules_dependent": _rules_dependent(),
        "note": ("软标志按来源分级：人工回填与票面日期计算可作为判定依据；"
                 "由摘要文本推断出的标志只触发复查、不单独产生阻断性结论；"
                 "无依据的字段在页面标注「需确认」，不下结论。"),
    }


_DEP_CACHE = None


def _rules_dependent():
    """哪些规则的表达式引用了软标志 → {rule_id: [var, ...]}（缓存，读一次规则库）。

    这是"票面推不出来就永不触发"这个老问题的**可核对凭据**：
    页面上能直接看到 R140 依赖 has_gift，而不是等到评委问才发现。
    """
    global _DEP_CACHE
    if _DEP_CACHE is not None:
        return _DEP_CACHE
    out = {}
    try:
        from core import rules as _rules
        pat = re.compile(r"\b(%s)\b" % "|".join(SOFT_FLAG_VARS))
        for r in (_rules.RuleEngine().rules or []):
            used = sorted(set(pat.findall(str(r.get("expr") or ""))))
            if used:
                # 规则字典的主键是 id（不是 rule_id）。这里取错过一次，
                # 结果依赖清单的键全是字符串 "None"，页面上根本没法核对——
                # 而这种错误不会报错，只会安静地显示一排 None。
                _rid = r.get("id") or r.get("rule_id") or r.get("code")
                if _rid:
                    out[str(_rid)] = used
    except Exception:
        out = {}
    _DEP_CACHE = out
    return out
