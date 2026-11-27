"""
core/remediation.py —— 整改建议实例化

问题：规则里的 fix_hint 是规则级的一句话，所有命中该规则的凭证拿到的建议完全相同。
      会计拿到"补齐对应层级的事前审批记录"时，并不知道要补哪个层级、多少钱超标。

做法：给规则的 fix_hint 支持占位符，复核时用这张凭证的真实要素回填，
      并按「错误定性 → 引用具体原文 → 可执行的下一步」三段式组织。

占位符：
  {amount}      本笔金额（千分位）
  {limit}       本规则对应的标准限额（从表达式推导）
  {exceed}      超出金额
  {ratio}       超标倍数
  {summary}     凭证摘要
  {subject}     原填科目
  {clause}      准则名称
  {clause_id}   准则编号
  {rule_id}     规则编号
  {days}        相关天数（住宿晚数/出差天数/报销天数，取第一个有值的）
  {rate}        每晚单价
  {attendees}   陪同人数
  {level}       职级
  {city}        城市级别
"""
import re

# 规则 → (限额说明, 限额值, 相关天数字段, 限额单位)
# 限额单位决定怎么表述影响：金额类可以算"超出多少、几倍"，天数类只能算"超了多少天"。
_RULE_LIMITS = {
    "R040": ("一线城市 18 级及以上 1500 元/晚", 1500, "nights", "money_per_night"),
    "R041": ("二线城市 1000 元/晚", 1000, "nights", "money_per_night"),
    "R042": ("其他地区 800 元/晚", 800, "nights", "money_per_night"),
    "R043": ("国际核心城市 300 美元/晚（折合不超过 2000 元/晚）", 2000, "nights", "money_per_night"),
    "R002": ("单笔 5000 元需事前审批", 5000, None, "money"),
    "R003": ("大额支出 10 万元需财务总监终审", 100000, None, "money"),
    "R006": ("业务招待费单次 3000 元", 3000, None, "money"),
    "R010": ("业务招待费刚性上限 5 万元", 50000, None, "money"),
    "R007": ("国内出差 5000 元需分管领导审批", 5000, None, "money"),
    "R070": ("国际出差 10000 元需分管领导及财务总监审批", 10000, None, "money"),
    "R071": ("业务招待费单笔超 5000 元须报分管副总裁", 5000, None, "money"),
    "R012": ("原材料采购 10000 元需比价单", 10000, None, "money"),
    "R013": ("工资总额 20 万元需专项说明", 200000, None, "money"),
    "R014": ("房租月租 10 万元需预算复核", 100000, None, "money"),
    "R015": ("会议费 30000 元需会议通知与签到表", 30000, None, "money"),
    "R016": ("培训费 50000 元需培训计划备案", 50000, None, "money"),
    "R076": ("业务招待费人均 600 元", 600, "attendee_count", "money_per_person"),
    "R052": ("市内交通费每月 500 元、通讯费每月 300 元", 500, None, "money"),
    "R060": ("国内伙食补助 100 元/天（一线 150、二线及以下 120）", 100, "meal_days", "money_per_day"),
    "R061": ("国际伙食补助 200 元/天", 200, "meal_days", "money_per_day"),
    "R150": ("差旅费用标准（按孰严口径）", 1500, "nights", "money_per_night"),
    "R151": ("业务招待费刚性上限 5 万元", 50000, None, "money"),
    # 天数类：限额是天数，不能与金额比
    "R090": ("报销原则上应在 3 个月内提交", 90, "receipt_age_days", "days"),
    "R091": ("报销不得超过 6 个月", 180, "receipt_age_days", "days"),
    "R113": ("出差结束后 5 个工作日内提交报销单", 5, "submit_delay_days", "days"),
    "R121": ("大额支出 5000 元须及时复核", 5000, None, "money"),
    "R130": ("财务审核通过后 3 个工作日内付款", 3, "payment_days", "days"),
    "R131": ("退回补正须在 3 个工作日内完成", 3, "rectify_days", "days"),
}

# 错误分类 → 「下一步」的候选清单（会计场景的"依据来源"）
_NEXT_STEPS = {
    "accounting_error": "核对原始单据与分录方向、金额、科目，修正后重新提交并在摘要注明原因",
    "condition_missing": "补齐缺失的单据或附件后重新提交；确无单据的，写明情况说明并附审批",
    "approval_missing": "补齐对应层级的事前审批记录再入账；确属紧急的走事后追认并附紧急情况说明",
    "standard_exceeded": "按标准重新拆分报销，超标部分由个人承担或由分管领导特批说明",
    "timing_issue": "说明未及时办理的原因并申请特批；超过制度时限的，本次不予受理",
    "compliance_risk": "立即停止该笔处理并上报主管，按违规处理流程处理",
}


def _fmt_num(v):
    try:
        return "{:,}".format(int(round(float(v))))
    except Exception:
        return str(v)


def _limit_of(rule_id):
    return _RULE_LIMITS.get(rule_id)


def build_remediation(hit, ctx):
    """为一条规则命中生成实例化的整改建议。

    返回 {action, impact, next_step, text, filled}
    """
    ctx = ctx or {}
    rule_id = hit.get("rule_id") or ""
    amount = ctx.get("amount")
    if amount is None:
        try:
            amount = float(hit.get("amount") or 0)
        except Exception:
            amount = 0
    limit_info = _limit_of(rule_id)
    limit_val = limit_info[1] if limit_info else None
    limit_desc = limit_info[0] if limit_info else None
    limit_unit = limit_info[3] if limit_info else "money"

    # 住宿类规则的标准随职级变化，从 ctx 实时算
    if rule_id in ("R040", "R041", "R042", "R150"):
        level = ctx.get("staff_level") or "13-"
        city = ctx.get("city_tier") or "一线"
        table = {"一线": {"18+": 1500, "14-17": 800, "13-": 500},
                 "二线": {"18+": 1000, "14-17": 800, "13-": 500},
                 "其他": {"18+": 800, "14-17": 800, "13-": 500}}
        limit_val = table.get(city, table["一线"]).get(level, 500)
        limit_desc = "%s城市 %s 级住宿标准 %s 元/晚" % (city, level, _fmt_num(limit_val))

    # 招待人均：标准 600 元/人
    if rule_id == "R076":
        limit_val = 600
        limit_desc = "业务招待费人均 600 元"

    values = {
        "amount": _fmt_num(amount),
        "summary": ctx.get("summary") or "（摘要未填写）",
        "subject": ctx.get("subject") or "（未填科目）",
        "clause": hit.get("clause") or "",
        "clause_id": hit.get("clause_id") or rule_id,
        "rule_id": rule_id,
        "level": ctx.get("staff_level") or "",
        "city": ctx.get("city_tier") or "",
    }

    # ---- 按限额单位分别计算"超出多少" ----
    # money：金额与金额比（可算超出额与倍数）
    # money_per_day：日标准 × 天数 = 可报总额（与总额比）
    # money_per_night：每晚单价 vs 每晚限额（绝不拿凭证总额比每晚限额，
    #                  否则会算出"超标 176 倍"这种荒谬结论）
    # money_per_person：人均 = 总额 / 陪同人数，再与人均限额比
    # days：天数与天数比（**不能与金额比**，否则会算出"超出 1910 倍"这种荒谬结论）
    compare_amount = amount
    if limit_val is not None:
        if limit_unit == "days":
            base_days = ctx.get(limit_info[2]) if (limit_info and limit_info[2]) else None
            if base_days is None:
                for k in ("receipt_age_days", "submit_delay_days", "payment_days",
                          "rectify_days", "days", "meal_days", "nights"):
                    if ctx.get(k):
                        base_days = ctx[k]
                        break
            try:
                d = float(base_days or 0) - float(limit_val)
                values["days"] = str(int(base_days)) if base_days else "—"
                values["exceed"] = ("超 %d 天" % int(d)) if d > 0 else "未超"
                values["ratio"] = "—"
                compare_amount = float(base_days or 0)
                limit_val_eff = float(limit_val)
                values["limit"] = "%d 天" % int(limit_val)
            except Exception:
                values["exceed"] = "—"
                values["ratio"] = "—"
                values["limit"] = "—"
                limit_val = None
                compare_amount = amount
        elif limit_unit == "money_per_day":
            ndays = ctx.get(limit_info[2]) if (limit_info and limit_info[2]) else None
            try:
                n = float(ndays or 0)
                allowed = float(limit_val) * n
                values["days"] = str(int(n)) if n else "—"
                values["limit"] = "%s 元/天 × %d 天 = %s 元" % (
                    _fmt_num(limit_val), int(n), _fmt_num(allowed))
                compare_amount = float(amount or 0)
                limit_val_eff = allowed
                if compare_amount > allowed > 0:
                    values["exceed"] = _fmt_num(compare_amount - allowed)
                    values["ratio"] = "%.1f 倍" % (compare_amount / allowed)
                else:
                    values["exceed"] = "0"
                    values["ratio"] = "—"
                limit_val = allowed
            except Exception:
                values["exceed"] = "—"
                values["ratio"] = "—"
                values["limit"] = "—"
                limit_val = None
        elif limit_unit == "money_per_night":
            # 优先用录入的每晚单价；没有则用 总额/晚数 折算；两者都没有则不输出倍数
            per_night = None
            try:
                rr = float(ctx.get("room_rate") or 0)
                if rr > 0:
                    per_night = rr
            except Exception:
                per_night = None
            nights = None
            try:
                nights = float(ctx.get("nights") or 0)
            except Exception:
                nights = 0
            if per_night is None and nights > 0:
                try:
                    per_night = float(amount or 0) / nights
                except Exception:
                    per_night = None
            values["nights"] = str(int(nights)) if nights else "—"
            if per_night is not None:
                values["limit"] = "%s 元/晚（%d 晚）" % (_fmt_num(limit_val), int(nights)) \
                    if nights else "%s 元/晚" % _fmt_num(limit_val)
                compare_amount = per_night
                limit_val_eff = float(limit_val)
                values["per_night"] = _fmt_num(per_night)
                if per_night > limit_val_eff > 0:
                    values["exceed"] = _fmt_num(per_night - limit_val_eff)
                    values["ratio"] = "%.1f 倍" % (per_night / limit_val_eff)
                else:
                    values["exceed"] = "0"
                    values["ratio"] = "—"
            else:
                # 无法折算每晚单价：如实说明，不编造倍数
                values["limit"] = "%s 元/晚" % _fmt_num(limit_val)
                values["per_night"] = "—"
                values["exceed"] = "—"
                values["ratio"] = "—"
        elif limit_unit == "money_per_person":
            # 人均 = 总额 / 人数，与人均限额比
            attendees = 0
            try:
                attendees = int(float(ctx.get("attendee_count") or 0))
            except Exception:
                attendees = 0
            values["attendees"] = str(attendees) if attendees else "—"
            if attendees > 0:
                per_person = float(amount or 0) / attendees
                values["limit"] = "%s 元/人 × %d 人 = %s 元" % (
                    _fmt_num(limit_val), attendees, _fmt_num(limit_val * attendees))
                values["per_person"] = _fmt_num(per_person)
                compare_amount = per_person
                limit_val_eff = float(limit_val)
                if per_person > limit_val_eff > 0:
                    values["exceed"] = _fmt_num(per_person - limit_val_eff)
                    values["ratio"] = "%.1f 倍" % (per_person / limit_val_eff)
                else:
                    values["exceed"] = "0"
                    values["ratio"] = "—"
            else:
                values["limit"] = "%s 元/人" % _fmt_num(limit_val)
                values["per_person"] = "—"
                values["exceed"] = "—"
                values["ratio"] = "—"
        else:
            limit_val_eff = float(limit_val) if limit_val is not None else None
            try:
                diff = float(amount or 0) - (limit_val_eff or 0)
                values["exceed"] = _fmt_num(diff) if diff > 0 else "0"
                values["ratio"] = ("%.1f 倍" % (float(amount or 0) / limit_val_eff)) \
                    if (limit_val_eff or 0) > 0 else "—"
                values["limit"] = _fmt_num(limit_val)
            except Exception:
                values["exceed"] = "—"
                values["ratio"] = "—"
                values["limit"] = "—"
    else:
        values["limit"] = "—"
        values["exceed"] = "—"
        values["ratio"] = "—"

    # 天数类字段
    days = None
    if limit_info and limit_info[2]:
        days = ctx.get(limit_info[2])
    if days is None:
        for k in ("nights", "meal_days", "receipt_age_days", "submit_delay_days", "days"):
            if ctx.get(k):
                days = ctx[k]
                break
    values["days"] = str(days) if days else "—"
    values["rate"] = _fmt_num(ctx.get("room_rate")) if ctx.get("room_rate") else "—"
    values["attendees"] = str(ctx.get("attendee_count")) if ctx.get("attendee_count") else "—"

    # ---- 三段式组装 ----
    # ① 错误定性：引用具体原文（凭证摘要/金额/科目）
    quote = "「%s」" % (ctx.get("summary") or "（摘要未填写）")
    if amount:
        quote += "，金额 %s 元" % _fmt_num(amount)
    if ctx.get("subject"):
        quote += "，原填科目 %s" % ctx["subject"]
    action = "%s：%s" % (hit.get("msg") or hit.get("clause") or "存在问题", quote)

    # ② 影响：这张凭证具体会怎样
    impact = hit.get("human_effect") or ""
    if limit_val is not None:
        try:
            if limit_unit == "days":
                # 天数类：只说超了多少天，不与金额混算
                if compare_amount and compare_amount > float(limit_val):
                    impact = ("本笔已 %s 天，制度要求 %s。%s"
                              % (values["days"], limit_desc, impact))
                else:
                    impact = "适用时限：%s。%s" % (limit_desc, impact)
            elif limit_unit == "money_per_day":
                if compare_amount > float(limit_val or 0) > 0:
                    impact = ("本笔 %s 元，按标准应为 %s，超出 %s（%s）。%s"
                              % (_fmt_num(amount), values["limit"],
                                 values["exceed"], values["ratio"], impact))
                else:
                    impact = "本笔 %s 元，按标准应为 %s。%s" % (
                        _fmt_num(amount), values["limit"], impact)
            elif limit_unit == "money_per_night":
                if values.get("per_night") not in (None, "—"):
                    if compare_amount > float(limit_val or 0) > 0:
                        impact = ("每晚约 %s 元，标准为 %s，每晚超出 %s（%s）。%s"
                                  % (values["per_night"], limit_desc,
                                     values["exceed"], values["ratio"], impact))
                    else:
                        impact = "每晚约 %s 元，标准为 %s（未超标准）。%s" % (
                            values["per_night"], limit_desc, impact)
                else:
                    # 没有晚数、没有单价：不编数字，说明缺什么
                    impact = ("标准为 %s。本笔缺少住宿晚数或每晚单价，"
                              "请补充后核验是否超标。%s" % (limit_desc, impact))
            elif limit_unit == "money_per_person":
                if values.get("per_person") not in (None, "—"):
                    if compare_amount > float(limit_val or 0) > 0:
                        impact = ("人均 %s 元，标准为 %s，人均超出 %s（%s）。%s"
                                  % (values["per_person"], limit_desc,
                                     values["exceed"], values["ratio"], impact))
                    else:
                        impact = "人均 %s 元，标准为 %s（未超标准）。%s" % (
                            values["per_person"], limit_desc, impact)
                else:
                    impact = ("标准为 %s。本笔缺少陪同人数，请补充后核验是否超标。%s"
                              % (limit_desc, impact))
            else:
                if float(amount or 0) > float(limit_val or 0):
                    impact = ("本笔 %s 元，标准为 %s，超出 %s（%s）。%s"
                              % (_fmt_num(amount), limit_desc,
                                 values["exceed"], values["ratio"], impact))
                else:
                    impact = "本笔 %s 元，标准为 %s（未超标准，但要件/审批仍需核对）。%s" % (
                        _fmt_num(amount), limit_desc, impact)
        except Exception:
            pass
    elif limit_desc:
        impact = "适用标准：%s。%s" % (limit_desc, impact)

    # ③ 下一步：可执行的动作 + 候选依据清单
    from core import mistakes as _mk
    etype = _mk.classify_hit(hit)
    next_step = _NEXT_STEPS.get(etype, "按制度要求补充材料或说明原因后重新提交")

    # 回填 fix_hint 里的占位符
    fix = hit.get("fix_hint") or ""
    filled = True
    def _sub(m):
        nonlocal filled
        key = m.group(1)
        if key in values:
            return str(values[key])
        filled = False
        return m.group(0)
    fix = re.sub(r"\{(\w+)\}", _sub, fix)
    if fix and fix != (hit.get("fix_hint") or ""):
        next_step = fix if not next_step else next_step

    text = " ".join(x for x in [action, impact, next_step] if x)
    return {
        "action": action,
        "impact": impact,
        "next_step": next_step,
        "text": text,
        "error_type": etype,
        "error_label": _mk.ERROR_LABELS.get(etype, etype),
        "filled": filled,
        "limit": limit_desc,
    }


def build_all(rule_hits, ctx):
    """为一次复核的全部命中生成整改建议列表。"""
    out = []
    for h in (rule_hits or []):
        try:
            out.append(build_remediation(h, ctx))
        except Exception:
            out.append({
                "action": h.get("msg") or h.get("clause") or "",
                "impact": h.get("human_effect") or "",
                "next_step": h.get("fix_hint") or "",
                "text": h.get("fix_hint") or h.get("msg") or "",
                "error_type": "condition_missing",
                "error_label": "要件缺失",
                "filled": False,
                "limit": "",
            })
    return out
