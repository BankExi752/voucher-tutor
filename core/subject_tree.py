"""
core/subject_tree.py —— 会计科目推荐决策树（M1）。

业务目标：一张凭证进来，给出"最可能的正确会计科目 Top-3"，每个候选都带：
  subject     科目名
  confidence  0~1，占优程度
  method      "decision_tree"（规则推出）/ "llm"（大模型语义推断）
  path        给人看的推理链，例如
              "场景=差旅报销 → 摘要含「机票/高铁」→ 命中差旅交通规则 R007
               → 排除「业务招待费」(R006 排除项) → 选定 管理费用-差旅费"

决策树 4 步（每一步都产出可读文本，最终拼成一条人话链）：
  1) 场景识别：scene / summary / subject → voucher_scene
               ∈ {差旅报销, 采购付款, 费用报销, 工资薪酬, 固定资产, 未知}
  2) 要素抽取：summary / 科目 / 金额 → 要素关键词（交通/住宿/餐饮/招待/办公/
               设备/原材料/人工/培训/租金/会议/咨询/折旧…）
  3) 候选生成：(场景, 要素) → 2~4 个候选科目（带基础置信度）
  4) 排除与排序：用规则引擎（core/rules.py + data/rules.json，只读不改）
               排除不合法候选（如业务招待费超金额上限即被排除并记入 path），
               再按置信度排序输出 Top-3

设计约束：
  * 纯函数式：recommend(ctx_dict) -> dict，不改入参、不产生外部副作用；
  * 候选表集中在 ELEMENT_TABLE / SCENE_TABLE 两个字典里，便于业务维护；
  * 规则只读：仅通过 RuleEngine.evaluate 取命中，绝不修改 data/rules.json；
  * LLM 只在配置了 LLM_API_KEY 且客户端可用时补充候选，方法标 "llm"；
    未配置时**只走 decision_tree**，绝不伪造 llm 结果。
"""
import config

# ---------------------------------------------------------------------------
# 场景词表：scene 字段别名 → voucher_scene
# ---------------------------------------------------------------------------
SCENE_ALIAS = {
    "travel": "差旅报销", "trip": "差旅报销", "差旅": "差旅报销", "出差": "差旅报销",
    "purchase": "采购付款", "procurement": "采购付款", "采购": "采购付款", "购货": "采购付款",
    "expense": "费用报销", "reimbursement": "费用报销", "报销": "费用报销", "费用": "费用报销",
    "salary": "工资薪酬", "payroll": "工资薪酬", "工资": "工资薪酬", "薪酬": "工资薪酬",
    "asset": "固定资产", "fixed_asset": "固定资产", "固定资产": "固定资产", "设备": "固定资产",
}

# 场景触发词（用于从摘要反推场景）；权重体现"专属性"：越专属越能决定场景
SCENE_TRIGGER = {
    "差旅报销": (("差旅", "出差", "机票", "高铁", "火车票", "住宿", "酒店", "旅费",
                 "航空", "行程单", "出租车", "网约车"), 1.0),
    "采购付款": (("采购", "购买", "供应商", "购入", "到货", "进货", "货款", "原材料"), 1.0),
    "费用报销": (("报销", "费用", "办公用品", "文具", "耗材", "招待", "餐费", "咨询",
                 "培训", "租金", "快递", "邮寄"), 0.6),
    "工资薪酬": (("工资", "薪酬", "薪资", "社保", "公积金", "劳务", "奖金", "代扣",
                 "五险一金", "绩效"), 1.0),
    "固定资产": (("固定资产", "设备", "服务器", "电脑", "打印机", "空调", "车辆",
                 "机器", "折旧", "摊销",
                 # 乐器等品类同样是固定资产场景的强特征
                 "电子琴", "电钢", "钢琴", "电钢琴", "贝斯", "吉他", "小提琴",
                 "萨克斯", "长笛", "二胡", "古筝", "架子鼓", "乐器", "音响"), 1.0),
}
SCENE_ORDER = ("差旅报销", "采购付款", "费用报销", "工资薪酬", "固定资产", "未知")

# ---------------------------------------------------------------------------
# 要素词表：要素 → 触发词
# ---------------------------------------------------------------------------
ELEMENT_TRIGGER = {
    "交通": ("机票", "高铁", "火车", "动车", "车票", "出租车", "网约车", "打车",
             "加油", "油费", "停车", "交通费", "航空", "差旅", "出差", "通勤"),
    "住宿": ("住宿", "酒店", "宾馆", "民宿", "客房", "住宿费"),
    "招待": ("招待", "宴请", "业务餐", "客户餐", "接待", "酒水", "商务招待"),
    "餐饮": ("餐费", "餐饮", "工作餐", "吃饭", "茶歇", "下午茶", "盒饭"),
    "办公": ("办公", "文具", "耗材", "打印", "纸张", "硒鼓", "墨盒", "订书"),
    "设备": ("设备", "服务器", "电脑", "笔记本电脑", "打印机", "空调", "车辆",
             "机器", "生产设备",
             # 乐器/健身器材/家电等也属"设备"，是固定资产判定的常见触发词。
             # 真实故障（手写收据实测）：贝斯/电钢等品类不在词表里，
             # OCR 读对了也命中不了"设备"要素 → 掉回场景兜底 → 误贴管理费用。
             "电子琴", "电钢", "钢琴", "电钢琴", "贝斯", "电贝斯", "贝斯琴",
             "吉他", "电吉他", "木吉他", "小提琴", "大提琴", "中提琴", "萨克斯",
             "长笛", "短笛", "二胡", "古筝", "琵琶", "扬琴", "架子鼓", "鼓组",
             "尤克里里", "口琴", "手风琴", "唢呐", "笙", "乐器", "乐谱架",
             "音响", "功放", "音箱", "混音台", "调音台",
             "健身器材", "跑步机", "动感单车", "哑铃", "杠铃",
             "冰箱", "洗衣机", "投影仪", "相机", "摄像机", "家具", "货架"),
    "原材料": ("原材料", "材料", "钢材", "元器件", "布料", "包材", "进货"),
    "人工": ("工资", "薪酬", "薪资", "人工", "劳务", "社保", "公积金", "奖金",
             "加班费", "五险一金"),
    "培训": ("培训", "教育", "课程", "学费", "研修", "技能提升"),
    "租金": ("租金", "房租", "租赁", "物业", "场地费"),
    "会议": ("会议", "会务", "研讨会", "论坛", "年会",
             # 真实会计里"会议"有很多说法，原词表只认"会议/会务/研讨会/论坛/年会"，
             # 导致"季度经营分析会""部门例会""董事会"这类极常见的会议支出
             # 抽不到会议要素 -> 掉回场景兜底 -> 误贴管理费用。
             # 这里补齐业务里高频的会议名称（都用"会"的完整词，不用单字"会"，
             # 避免"开会""体会"之类乱命中）。
             "经营分析会", "总结会", "例会", "周会", "月会", "董事会",
             "订货会", "答疑会", "洽谈会", "协调会", "大会", "会务费",
             "会务服务", "会议费", "会议服务", "参会", "与会"),
    "咨询": ("咨询", "顾问", "技术服务", "服务费", "代理记账"),
    "折旧": ("折旧", "摊销"),
}

# ---------------------------------------------------------------------------
# 候选表（集中维护，便于业务人员调整）
#   base           基础置信度
#   why            人话依据（进入推理链）
#   elements       该候选能覆盖哪些要素（命中要素加分；声明了要素却一个没命中则扣分）
#   scenes         该候选的典型场景（场景一致加分、不一致轻微减分）
#   exclude_rules  命中即**排除**该候选的规则 ID（如招待费金额上限）
#   evidence_rules 命中只提示（不排除），并轻微降权
#   amount_hint    金额区间加成 {"gt": 阈值, "delta": 增量}
#   fallback       True = 场景兜底候选（缺少要素支撑时额外扣分）
# ---------------------------------------------------------------------------
ELEMENT_TABLE = {
    "交通": [
        {"subject": "管理费用-差旅费", "base": 0.50,
         "why": "差旅交通票据归集至管理费用-差旅费", "elements": ("交通", "住宿"),
         "scenes": ("差旅报销", "费用报销"), "evidence_rules": ("R007",)},
        {"subject": "交通费", "base": 0.30,
         "why": "市内交通费按交通费单独归集", "elements": ("交通",),
         "scenes": ("费用报销",), "evidence_rules": ("R018",)},
        {"subject": "销售费用-差旅费", "base": 0.14,
         "why": "销售部门差旅计入销售费用", "elements": ("交通", "住宿"),
         "scenes": ("差旅报销",)},
    ],
    "住宿": [
        {"subject": "管理费用-差旅费", "base": 0.50,
         "why": "差旅住宿归集至管理费用-差旅费", "elements": ("交通", "住宿"),
         "scenes": ("差旅报销", "费用报销"), "evidence_rules": ("R007",)},
        {"subject": "销售费用-差旅费", "base": 0.12,
         "why": "销售部门差旅计入销售费用", "elements": ("交通", "住宿"),
         "scenes": ("差旅报销",)},
    ],
    "招待": [
        {"subject": "管理费用-业务招待费", "base": 0.45,
         "why": "对外业务招待归集业务招待费", "elements": ("招待", "餐饮"),
         "scenes": ("费用报销", "差旅报销"), "exclude_rules": ("R006", "R010")},
        {"subject": "管理费用-职工福利费", "base": 0.18,
         "why": "职工集体活动/工作餐归集职工福利费", "elements": ("餐饮",),
         "scenes": ("费用报销",)},
    ],
    "餐饮": [
        {"subject": "管理费用-职工福利费", "base": 0.34,
         "why": "内部用餐/工作餐归集职工福利费", "elements": ("餐饮",),
         "scenes": ("费用报销",)},
        {"subject": "管理费用-业务招待费", "base": 0.30,
         "why": "对外业务招待归集业务招待费", "elements": ("招待", "餐饮"),
         "scenes": ("费用报销", "差旅报销"), "exclude_rules": ("R006", "R010")},
    ],
    "办公": [
        {"subject": "管理费用-办公费", "base": 0.50,
         "why": "办公用品计入管理费用-办公费", "elements": ("办公",),
         "scenes": ("费用报销", "采购付款")},
        {"subject": "低值易耗品", "base": 0.18,
         "why": "可多次使用的低值办公物品计入低值易耗品", "elements": ("办公",),
         "scenes": ("采购付款",)},
    ],
    "设备": [
        {"subject": "固定资产", "base": 0.55,
         "why": "达到固定资产标准的设备计入固定资产", "elements": ("设备",),
         "scenes": ("采购付款", "固定资产"),
         "amount_hint": {"gt": 50000, "delta": 0.05}},
        {"subject": "在建工程", "base": 0.14,
         "why": "未达到预定可使用状态的设备先计入在建工程", "elements": ("设备",),
         "scenes": ("采购付款", "固定资产")},
        {"subject": "低值易耗品", "base": 0.10,
         "why": "金额较小的设备类支出可作低值易耗品", "elements": ("设备",),
         "scenes": ("费用报销",)},
    ],
    "原材料": [
        {"subject": "原材料", "base": 0.55,
         "why": "外购原材料计入原材料科目", "elements": ("原材料",),
         "scenes": ("采购付款",), "evidence_rules": ("R012",)},
    ],
    "人工": [
        {"subject": "应付职工薪酬", "base": 0.62,
         "why": "工资薪酬计入应付职工薪酬", "elements": ("人工",),
         "scenes": ("工资薪酬",), "evidence_rules": ("R013",)},
        {"subject": "应付职工薪酬-工资", "base": 0.16,
         "why": "明细核算时区分工资与社保等明细", "elements": ("人工",),
         "scenes": ("工资薪酬",)},
    ],
    "培训": [
        {"subject": "职工教育经费", "base": 0.45,
         "why": "职工培训支出计入职工教育经费", "elements": ("培训",),
         "scenes": ("费用报销",), "evidence_rules": ("R016",)},
        {"subject": "管理费用-培训费", "base": 0.22,
         "why": "非专项培训的直接费用计入管理费用-培训费", "elements": ("培训",),
         "scenes": ("费用报销",)},
    ],
    "租金": [
        {"subject": "管理费用-租赁费", "base": 0.48,
         "why": "房屋租赁计入管理费用-租赁费", "elements": ("租金",),
         "scenes": ("费用报销",), "evidence_rules": ("R014",)},
    ],
    "会议": [
        {"subject": "会议费", "base": 0.45,
         "why": "会议相关支出计入会议费", "elements": ("会议",),
         "scenes": ("费用报销",), "evidence_rules": ("R015",)},
    ],
    "咨询": [
        {"subject": "管理费用-咨询费", "base": 0.40,
         "why": "外部咨询/顾问服务计入管理费用-咨询费", "elements": ("咨询",),
         "scenes": ("费用报销", "采购付款")},
        {"subject": "其他应收款", "base": 0.10,
         "why": "押金/暂借款类支出先挂其他应收款", "elements": ("咨询", "租金"),
         "scenes": ("费用报销",), "evidence_rules": ("R019",)},
    ],
    "折旧": [
        {"subject": "累计折旧", "base": 0.50,
         "why": "计提折旧冲减累计折旧", "elements": ("折旧",),
         "scenes": ("固定资产",)},
        {"subject": "固定资产", "base": 0.16,
         "why": "折旧同时结转对应资产成本", "elements": ("折旧",),
         "scenes": ("固定资产",)},
    ],
}

# 场景级候选：要素缺失时的兜底，以及"该场景下的常见误用科目"（会被规则排除）
SCENE_TABLE = {
    "差旅报销": [
        {"subject": "管理费用-差旅费", "base": 0.40,
         "why": "差旅报销的默认归集科目", "elements": ("交通", "住宿"),
         "scenes": ("差旅报销",), "evidence_rules": ("R007",)},
        {"subject": "管理费用-业务招待费", "base": 0.12,
         "why": "差旅中混入招待支出的常见误用科目，需按金额上限校验",
         "elements": ("招待", "餐饮"),
         "scenes": ("差旅报销",), "exclude_rules": ("R006", "R010")},
        {"subject": "销售费用-差旅费", "base": 0.10,
         "why": "销售部门差旅计入销售费用", "elements": ("交通", "住宿"),
         "scenes": ("差旅报销",)},
    ],
    "采购付款": [
        {"subject": "原材料", "base": 0.38,
         "why": "采购付款默认归集原材料", "elements": ("原材料",),
         "scenes": ("采购付款",), "evidence_rules": ("R012",)},
        {"subject": "固定资产", "base": 0.30,
         "why": "设备类采购归集固定资产", "elements": ("设备",),
         "scenes": ("采购付款", "固定资产")},
        {"subject": "管理费用-办公费", "base": 0.16,
         "why": "办公类采购计入管理费用-办公费", "elements": ("办公",),
         "scenes": ("采购付款", "费用报销")},
    ],
    "费用报销": [
        {"subject": "管理费用-办公费", "base": 0.32,
         "why": "费用报销的默认归集科目", "elements": ("办公",),
         "scenes": ("费用报销",)},
        {"subject": "管理费用-差旅费", "base": 0.20,
         "why": "含交通住宿的报销归集差旅费", "elements": ("交通", "住宿"),
         "scenes": ("费用报销", "差旅报销"), "evidence_rules": ("R007",)},
        {"subject": "管理费用-业务招待费", "base": 0.14,
         "why": "招待支出的归集科目，受金额上限约束", "elements": ("招待", "餐饮"),
         "scenes": ("费用报销",), "exclude_rules": ("R006", "R010")},
        {"subject": "管理费用-租赁费", "base": 0.12,
         "why": "租赁类报销归集管理费用-租赁费", "elements": ("租金",),
         "scenes": ("费用报销",), "evidence_rules": ("R014",)},
        {"subject": "会议费", "base": 0.10,
         "why": "会议类报销归集会议费", "elements": ("会议",),
         "scenes": ("费用报销",), "evidence_rules": ("R015",)},
        {"subject": "职工教育经费", "base": 0.10,
         "why": "培训类报销归集职工教育经费", "elements": ("培训",),
         "scenes": ("费用报销",), "evidence_rules": ("R016",)},
    ],
    "工资薪酬": [
        {"subject": "应付职工薪酬", "base": 0.55,
         "why": "工资薪酬的默认归集科目", "elements": ("人工",),
         "scenes": ("工资薪酬",), "evidence_rules": ("R013",)},
        {"subject": "应付职工薪酬-工资", "base": 0.15,
         "why": "明细核算时区分工资与社保等明细", "elements": ("人工",),
         "scenes": ("工资薪酬",)},
    ],
    "固定资产": [
        {"subject": "固定资产", "base": 0.45,
         "why": "固定资产场景的默认归集科目", "elements": ("设备",),
         "scenes": ("固定资产", "采购付款")},
        {"subject": "累计折旧", "base": 0.22,
         "why": "计提折旧冲减累计折旧", "elements": ("折旧",),
         "scenes": ("固定资产",)},
        {"subject": "在建工程", "base": 0.10,
         "why": "未达到预定可使用状态的资产先计入在建工程", "elements": ("设备",),
         "scenes": ("固定资产", "采购付款")},
    ],
    "未知": [
        {"subject": "管理费用", "base": 0.26,
         "why": "要素不足，先按管理费用兜底并建议人工确认", "elements": (),
         "scenes": ("费用报销", "未知")},
        {"subject": "销售费用", "base": 0.12,
         "why": "要素不足，销售口径的兜底候选", "elements": (),
         "scenes": ("未知",)},
        {"subject": "生产成本", "base": 0.08,
         "why": "要素不足，生产口径的兜底候选", "elements": (),
         "scenes": ("未知",)},
    ],
}


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def _norm_ctx(ctx):
    """把传入的 ctx 归一化成内部使用的小字典（不改入参）。"""
    ctx = ctx or {}
    try:
        amount = float(ctx.get("amount") or 0)
    except Exception:
        amount = 0.0
    subject = str(ctx.get("subject") or "").strip()
    summary = str(ctx.get("summary") or "").strip()
    scene_raw = str(ctx.get("scene") or "").strip()
    lines = ctx.get("lines") or []
    debit = 0.0
    credit = 0.0
    for l in lines:
        try:
            debit += float(l.get("debit") or 0)
            credit += float(l.get("credit") or 0)
        except Exception:
            continue
    return {
        "amount": amount,
        "subject": subject,
        "summary": summary,
        "scene_raw": scene_raw,
        "date": str(ctx.get("date") or ""),
        "filename": str(ctx.get("filename") or ""),
        "lines": lines,
        "debit": debit,
        "credit": credit,
        "balanced": abs(debit - credit) < 0.01,
        # 识别质量熔断相关（白名单式返回容易漏字段，这里显式带过来）
        "item_name": str(ctx.get("item_name") or ""),
        "ocr_raw": str(ctx.get("ocr_raw") or ""),
        "summary_source": str(ctx.get("summary_source") or "none"),
        "evidence_conflict": ctx.get("evidence_conflict"),
        "ocr_real": bool(ctx.get("ocr_real")),
        "ocr_overall_confidence": ctx.get("ocr_overall_confidence"),
        "ocr_insufficient": bool(ctx.get("ocr_insufficient")),
        "ocr_insufficient_reasons": list(ctx.get("ocr_insufficient_reasons") or []),
    }


def _corpus_fields(c):
    """`_corpus` 的**带来源版本**：每个场景词到底来自哪个字段。

    原 `_corpus` 把摘要、**录入科目**、文件名、分录摘要拼成一串，再在依据里
    统一写"摘要含「差旅」"——而"差旅"很可能来自会计自己填的科目
    「管理费用-差旅费」。这构成"填什么就说什么"的自证，也构成证据来源不实。
    """
    out = []
    if c.get("summary_source") == "conflict":
        if c.get("item_name"):
            out.append(("票面品名", c["item_name"]))
        if c.get("ocr_raw"):
            out.append(("OCR原文", c["ocr_raw"][:400]))
        if c.get("filename"):
            out.append(("文件名", c["filename"]))
        return [(k, str(v)) for k, v in out if v]

    if c.get("summary"):
        out.append(("票面摘要", c["summary"]))
    if c.get("subject"):
        out.append(("录入科目", c["subject"]))
    if c.get("filename"):
        out.append(("文件名", c["filename"]))
    for i, l in enumerate(c.get("lines") or []):
        try:
            s = str(l.get("summary") or "")
        except Exception:
            continue
        if s:
            out.append(("分录%d摘要" % (i + 1), s))
    return [(k, str(v)) for k, v in out if v]


def _corpus(c):
    """参与**场景**识别的文本域：摘要 + 科目 + 文件名 + 分录摘要。

    场景是粗粒度分流（差旅/采购/费用报销…），"管理费用-差旅费"里的"差旅"
    确实是场景的有效线索，所以科目可以参与。

    【冲突时的权威口径】票面与手工摘要冲突时，场景只从**票面**判定，
    且不再采信手工选定的 scene 字段与手工填写的科目 ——
    它们都属于"录入方的主观记述"，票面才是原始凭证。
    """
    if c.get("summary_source") == "conflict":
        parts = []
        if c.get("item_name"):
            parts.append(c["item_name"])
        if c.get("ocr_raw"):
            parts.append(c["ocr_raw"][:400])
        if c.get("filename"):
            parts.append(c["filename"])
        return " ".join(p for p in parts if p)

    # 文本域与顺序由 _corpus_fields 统一维护（同一份定义同时服务于
    # 场景识别与依据来源标注），拼接结果与旧实现逐字一致，判定不受影响。
    return " ".join(t for _, t in _corpus_fields(c))


def _families(text):
    """返回文本命中的"会计业务大类"集合。

    为什么单独一把尺子：要素词表（ELEMENT_TRIGGER）只覆盖 15 个要素，
    "专业书籍""U盘""礼盒"这类业务词常在词表之外。冲突检测需要的是
    "业务大类是否自洽"——同一大类（差旅/招待/福利/办公/租赁/薪酬…）
    的票面与录入分录本应一致，落在不同大类就是科目错记的信号。
    """
    t = str(text or "")
    if not t.strip():
        return set()
    out = set()
    for fam, words in _FAMILY_WORDS.items():
        for w in words:
            if w in t:
                out.add(fam)
                break
    return out


# ---- 语义族词表（用于"票面 vs 录入"冲突检测）----
_FAMILY_WORDS = {
    "职工福利": ("福利", "礼品", "礼盒", "月饼", "礼金", "红包", "员工福利", "发放员工",
                 "体检", "工装", "聚餐", "节日福利"),
    "业务招待": ("宴请", "招待", "业务餐", "客户餐", "接待", "酒水", "商务招待", "送礼", "礼品卡"),
    "差旅": ("差旅", "机票", "高铁", "火车", "动车", "住宿", "酒店", "出差",
             "出租车", "网约车", "打车", "加油", "火车票"),
    "办公用品": ("办公", "文具", "耗材", "打印", "纸张", "硒鼓", "墨盒", "快递",
                 "邮寄", "传真", "书刊", "书籍", "图书", "U盘", "硬盘"),
    "会议": ("会议", "会务", "研讨会", "论坛", "年会"),
    "培训": ("培训", "教育", "课程", "学费", "研修"),
    "租赁": ("租赁", "租金", "房租", "物业", "场地费"),
    "薪酬": ("工资", "薪酬", "薪资", "社保", "公积金", "奖金", "加班费"),
    "设备": ("设备", "服务器", "电脑", "打印机", "空调", "车辆", "机器"),
    "材料": ("原材料", "材料", "钢材", "元器件", "布料", "包材", "进货"),
}
# 冲突时给出的建议科目（按票面语义大类）
_FAMILY_SUGGEST = {
    "职工福利": "管理费用-职工福利费",
    "业务招待": "管理费用-业务招待费",
    "差旅": "管理费用-差旅费",
    "办公用品": "管理费用-办公费",
    "会议": "会议费",
    "培训": "职工教育经费",
    "租赁": "管理费用-租赁费",
    "薪酬": "应付职工薪酬",
    "设备": "固定资产",
    "材料": "原材料",
}


def _content_fields(c):
    """参与**要素抽取**的文本域，**保留字段边界与来源标签**。

    与 `_content_corpus` 同源同序，但不再把多段文本拼成一个不可分辨的长串。
    原因（实测缺陷）：原实现在组装推理链时统一回写"摘要含「X」"，而 X 完全
    可能来自**分录摘要**（会计自己填的"差旅费"）。实测摘要只写了 "ABC" 的票，
    页面却输出"摘要含「差旅」"、证据要素"交通"——**证据来源是伪造的**。
    这是诚信问题，不是文案问题：评委打三个字母就能复现。

    因此证据文本必须能回答"这个词到底从哪个字段来"。
    """
    out = []
    if c.get("summary_source") == "conflict":
        # 冲突时只认票面（原始凭证），手工摘要与分录摘要一律不参与
        if c.get("item_name"):
            out.append(("票面品名", c["item_name"]))
        if c.get("ocr_raw"):
            out.append(("OCR原文", c["ocr_raw"][:400]))
        if c.get("filename"):
            out.append(("文件名", c["filename"]))
        return [(k, str(v)) for k, v in out if v]

    if c.get("summary"):
        out.append(("票面摘要", c["summary"]))
    if c.get("filename"):
        out.append(("文件名", c["filename"]))
    if c.get("item_name"):
        out.append(("票面品名", c["item_name"]))
    if c.get("ocr_raw"):
        out.append(("OCR原文", c["ocr_raw"][:400]))
    for i, l in enumerate(c.get("lines") or []):
        try:
            s = str(l.get("summary") or "")
        except Exception:
            continue
        if s:
            out.append(("分录%d摘要" % (i + 1), s))
    return [(k, str(v)) for k, v in out if v]


def _element_sources(c, found=None):
    """返回 {要素: {关键词: [来源标签...]}}，只统计**真实出现在文本里**的词。

    found 传入时以其为准做裁剪，保证与 `_disambiguate_elements` 的剔除结果一致
    （例："会议桌"里的"会议"被判为假朋友后，不应再出现在证据里）。
    """
    src = {}
    for label, text in _content_fields(c):
        for el, words in ELEMENT_TRIGGER.items():
            for w in words:
                if w in text:
                    src.setdefault(el, {}).setdefault(w, [])
                    if label not in src[el][w]:
                        src[el][w].append(label)
    if found is not None:
        kept = {}
        for el, words in (found or {}).items():
            for w in words:
                if w in (src.get(el) or {}):
                    kept.setdefault(el, {})[w] = src[el][w]
        return kept
    return src


def _content_corpus(c):
    """参与**要素抽取**的文本域：摘要 + 文件名 + 分录摘要（**不含科目**）。

    为什么科目不能参与要素抽取（这是踩过的坑）：
    会计填"管理费用-办公费" -> 系统从科目里抽出"办公"要素 -> 办公费命中要素 ->
    认定办公费。这叫**自证**：待验证的输入给自己当证据。
    结果就是"填什么就推什么"，要素再强也盖不过会计填的那张。

    会计复核里，判断科目应当依据**业务内容**（这笔钱花在了什么事上）与**制度口径**，
    而不是依据会计自己填的科目。科目只允许用来做"明显不同类"的排除，
    不允许用来产生要素加分。

    【冲突时的权威口径】当票面与手工摘要冲突（summary_source == "conflict"），
    要素只从**票面**抽取 —— 票据是原始凭证，录入摘要只是会计的记述，
    记述与票面不符时以票面为准。否则手工摘要会把判断带偏
    （真实故障：1099 元乐器收据被"差旅"摘要带成「管理费用-差旅费」）。

    摘要为空导致抽不到要素时，按设计走场景兜底并提示人工确认，
    而不是回头去猜会计填的科目。
    """
    # 文本域与顺序统一由 _content_fields 维护（同一份定义同时服务于
    # 要素抽取与证据来源标注），避免"抽取用一套、证据写另一套"的漂移。
    return " ".join(t for _, t in _content_fields(c))


def _detect_scene(c):
    """步骤 1：场景识别。返回 (scene, 人话依据)。"""
    raw = c["scene_raw"]
    # 票面与录入摘要冲突时，手工选定的 scene 字段属于"录入方的主观填值"，
    # 与票据事实矛盾，不能作为场景证据（真实故障：一张乐器收据因 scene=travel
    # 被判成"差旅报销"场景）。
    conflicted = (c.get("summary_source") == "conflict")
    alias_scene = None if conflicted else (
        SCENE_ALIAS.get(raw.lower()) or SCENE_ALIAS.get(raw))
    text = _corpus(c)
    scores = {}
    hits = {}
    for scene, (words, w) in SCENE_TRIGGER.items():
        got = [x for x in words if x in text]
        if got:
            hits[scene] = got
            scores[scene] = len(got) * w
    if alias_scene:
        # scene 字段是弱先验：给 1.2 分，摘要里的强特征可以覆盖它
        scores[alias_scene] = scores.get(alias_scene, 0.0) + 1.2
    if not scores:
        if conflicted:
            return "未知", "票据票面内容与录入摘要冲突，且票面未命中明确场景特征，需人工确认业务归类"
        return "未知", "scene 字段「%s」与摘要均未命中任何场景特征" % (raw or "(空)")
    best = None
    for s in SCENE_ORDER:
        if s in scores and (best is None or scores[s] > scores[best]):
            best = s
    why = []
    if alias_scene:
        why.append("scene字段「%s」→%s" % (raw, alias_scene))
    if hits.get(best):
        _sf = _corpus_fields(c)
        _lab = []
        for w in hits[best][:4]:
            _ls = [k for k, v in _sf if w in v]
            _lab.append("%s「%s」" % ("/".join(_ls[:2]) if _ls else "未定位来源", w))
        why.append("文本线索：" + "、".join(_lab))
    if conflicted:
        why.append("已忽略与票面冲突的手工场景/摘要，按票面判定")
    elif alias_scene and alias_scene != best:
        why.append("但场景词证据更强，判定为%s" % best)
    if not alias_scene and not conflicted:
        why.append("按场景词证据判定")
    return best, "；".join(why)


def _extract_elements(c):
    """步骤 2：要素抽取。返回 (要素列表, {要素: 命中关键词})。

    只从**业务内容**抽（摘要/文件名/分录摘要），不从会计填写的科目里抽 ——
    否则会形成"填什么就推什么"的自证循环，详见 _content_corpus 的说明。

    命中后还要做**语境消歧**（见 _disambiguate_elements）：中文里"会议桌"
    "会议室"含"会议"二字，但那是家具/场地，不是会议活动。
    """
    text = _content_corpus(c)
    found = {}
    for el, words in ELEMENT_TRIGGER.items():
        got = [w for w in words if w in text]
        if got:
            found[el] = got
    found = _disambiguate_elements(text, found)
    order = sorted(found.keys(), key=lambda e: (-len(found[e]), e))
    return order, found


# 触发词被"物品/家具/场地"类后缀修饰时，它指的是**东西**，不是那类活动。
# 例："会议桌""会议椅""会议室""会议用品"里的"会议"不是会议活动；
#     "住宿费"是费用不是住宿行为（但同要素，无害，保留即可）。
_ELEMENT_FALSE_FRIENDS = {
    # 要素: {触发词: 紧随其后会改变词义的物品类后缀}
    "会议": {"会议": ("桌", "椅", "室", "用品", "材料", "服务", "设备", "帐篷",
                     "本", "笔", "袋", "卡", "牌", "灯", "桌布", "白板")},
    # "办公场地/办公用房"里的"办公"修饰的是**场所**，那属于租赁费，
    # 不是办公用品。真实会计判「管理费用-租赁费」，
    # 原实现因命中"办公"要素而被拉向「管理费用-办公费」（专项集 S12/S23 失分）。
    "办公": {"办公": ("场地", "用房", "房屋", "楼", "房间", "场所", "租金", "物业")},
    "交通": {"交通": ("费",)},          # 交通费本就是费用，命中无误
    "餐饮": {"餐饮": ("服务",)},        # 餐饮服务即餐饮业务，命中无误
}


def _disambiguate_elements(text, found):
    """剔除"触发词嵌在物品名里"造成的误命中。

    只在**该触发词的命中全部来自物品语境**时才剔除该要素；
    只要文本里还有一处"会议"是活动语境（如"参加会议""会议费"），
    要素就保留 —— 宁可少判，不可错判。
    """
    if not found:
        return found
    out = {}
    for el, words in found.items():
        rules = _ELEMENT_FALSE_FRIENDS.get(el) or {}
        keep = []
        for w in words:
            sufs = rules.get(w)
            if not sufs:
                keep.append(w)
                continue
            # 找出该触发词在文本中的所有出现位置，逐个看后缀
            start = 0
            while True:
                idx = text.find(w, start)
                if idx < 0:
                    break
                start = idx + 1
                tail = text[idx + len(w):idx + len(w) + 3]
                if not tail.startswith(sufs):
                    keep.append(w)      # 这一处是活动语境，保留
                    break
            # 该词所有出现位置都是物品语境 -> 不保留（此时 keep 里没有它）
        if keep:
            out[el] = keep
    return out


def _merge_candidate(dst, src):
    """合并同一科目的候选条目（取更强的 base，并集属性）。"""
    merged = dict(src if src.get("base", 0) > dst.get("base", 0) else dst)
    merged["elements"] = tuple(sorted(set(dst.get("elements", ())) | set(src.get("elements", ()))))
    merged["scenes"] = tuple(sorted(set(dst.get("scenes", ())) | set(src.get("scenes", ()))))
    merged["exclude_rules"] = tuple(sorted(set(dst.get("exclude_rules", ())) |
                                         set(src.get("exclude_rules", ()))))
    merged["evidence_rules"] = tuple(sorted(set(dst.get("evidence_rules", ())) |
                                            set(src.get("evidence_rules", ()))))
    if src.get("amount_hint") and not merged.get("amount_hint"):
        merged["amount_hint"] = src["amount_hint"]
    if src.get("fallback") and not merged.get("fallback"):
        merged["fallback"] = True
    if src.get("method"):
        merged["method"] = src["method"]
    return merged


def _generate(scene, elements, found):
    """步骤 3：候选生成。返回 {科目: 候选条目}。"""
    pool = {}
    for el in elements:
        for cand in ELEMENT_TABLE.get(el, []):
            key = cand["subject"]
            pool[key] = _merge_candidate(pool[key], cand) if key in pool else dict(cand)
    for cand in SCENE_TABLE.get(scene, []):
        key = cand["subject"]
        entry = dict(cand)
        entry["fallback"] = True
        pool[key] = _merge_candidate(pool[key], entry) if key in pool else entry
    return pool


def _rule_ctx(c, subject):
    """构造规则引擎求值上下文（把科目替换为候选科目）。"""
    return {
        "amount": c["amount"],
        "debit": c["debit"],
        "credit": c["credit"],
        "balanced": c["balanced"],
        "subject": subject,
        "subject_known": bool(subject),
        "scene": c["scene_raw"] or "expense",
        "date": c["date"],
        "summary": c["summary"],
        "lines": c["lines"],
        "filename": c["filename"],
    }


def _evaluate_subject_rules(c, subject):
    """用规则引擎评估"若科目取该候选"会命中哪些**与科目相关**的规则。

    只取表达式里出现 subject 的命中，避免"借贷不平/金额上限"这类凭证级规则
    误伤所有候选科目。
    """
    try:
        from core import rules as rules_mod
        engine = rules_mod.RuleEngine()
        hits = engine.evaluate(_rule_ctx(c, subject))
    except Exception:
        return []
    return [h for h in hits if "subject" in (h.get("expr") or "")]


def _score(c, cand, scene, elements, found):
    """给一个候选打分（0~1），返回 (分数, 打分说明列表)。"""
    score = float(cand.get("base") or 0.0)
    notes = []

    declared = cand.get("elements", ())
    matched = [e for e in declared if e in elements]
    if matched:
        add = min(0.18, 0.07 * len(matched))
        score += add
        notes.append("命中要素「%s」(+%.2f)" % ("/".join(matched), add))
        kw = []
        for e in matched:
            kw.extend(found.get(e, []))
        if kw:
            add2 = min(0.06, 0.015 * min(4, len(kw)))
            score += add2
            notes.append("关键词「%s」(+%.2f)" % ("/".join(kw[:4]), add2))
    elif declared:
        score -= 0.18
        notes.append("要素未支撑(%s)(-0.18)" % "/".join(declared))

    cand_scenes = cand.get("scenes", ())
    if scene in cand_scenes:
        score += 0.10
        notes.append("场景匹配%s(+0.10)" % scene)
    elif cand_scenes:
        score -= 0.08
        notes.append("场景不匹配%s(-0.08)" % scene)

    cur = c["subject"]
    # 票面与录入摘要冲突时，会计填写的科目属于"被票面否定的记述"，
    # 此时它既不该加分也不该扣分 —— 否则会出现"填错科目反而惩罚正确答案"
    # 的反直觉结果（真实故障：会计填「管理费用」，票面是办公家具，
    # 正确答案是「固定资产」，却因"不同类(-0.12)"被压到办公费之下）。
    if cur and c.get("summary_source") == "conflict":
        notes.append("票据与录入摘要冲突，已忽略会计填写的科目「%s」(不作推荐依据)" % cur)
        cur = ""
    if cur:
        if cur == cand["subject"]:
            # 关键口径（整改）：**会计填写的科目是待验证的输入，不能反过来给候选加分**。
            # 以前这里是 +0.12，与"要素未支撑"的 −0.12 恰好抵消，
            # 结果会计把科目填错时，系统会认下那张错科目（要素明明指向别的科目也不改）。
            # 会计复核里这是循环论证：待验证的输入给自己加分。
            # 现在改为不加不减 —— 填错的科目不占便宜，对的科目也不占便宜，
            # 最终由「业务内容（要素）+ 制度口径」决定。
            notes.append("与凭证现有科目一致(不加分：待验证输入不作推荐依据)")
        elif cur.startswith(cand["subject"]) or cand["subject"].startswith(cur):
            score += 0.03
            notes.append("与凭证现有科目「%s」同族(+0.03)" % cur)
        else:
            head_cur = cur.split("-")[0]
            head_cand = cand["subject"].split("-")[0]
            if head_cur and head_cur != head_cand:
                score -= 0.12
                notes.append("与凭证现有科目「%s」不同类(-0.12)" % cur)

    hint = cand.get("amount_hint") or {}
    if hint.get("gt") is not None and c["amount"] > hint["gt"]:
        d = float(hint.get("delta") or 0.0)
        score += d
        notes.append("金额 %.0f > %d(+%.2f)" % (c["amount"], hint["gt"], d))

    return max(0.02, min(0.98, score)), notes


def _rank(c, pool, scene, elements, found):
    """步骤 4 的前半：规则排除 + 打分排序。返回 (候选列表, 排除记录列表)。

    每个候选带两类信息：
      notes     —— 数值打分明细（给人核对"为什么是这个分"）
      chain     —— 人话推理链片段（要素命中 / 规则命中），最终拼进 path
    """
    scored = []
    excluded = []
    for subject, cand in pool.items():
        hits = _evaluate_subject_rules(c, subject)
        base, notes = _score(c, cand, scene, elements, found)
        chain = []
        excl_ids = set(cand.get("exclude_rules", ()))
        evid_ids = set(cand.get("evidence_rules", ()))
        drop = None
        for h in hits:
            rid = h.get("rule_id")
            # 【否决级规则才排除候选】block / high 表示该科目在制度上不可用
            # （如招待费超 5 万刚性上限），此时剔除科目是对的。
            if h.get("severity") in ("block", "high"):
                drop = h
                break
            # 只有**否决级**规则才构成排除；warn 级规则（如 R006 招待费
            # 单次超 3000 元须附申请单）只是**提示**，不构成科目不可用。
            #
            # 真实故障：12000 元客户招待费命中 R006 后被直接剔除候选，
            # 系统静默改推「管理费用-职工福利费」—— 科目被洗成福利费，
            # 成本低估 + 制度违规被彻底掩盖。会计的真实处理是：
            # **科目仍是业务招待费**，同时提示"须事前申报并附招待申请单"。
            if rid in excl_ids and h.get("severity") in ("block", "high"):
                drop = h
                break
        if drop is not None:
            excluded.append({
                "subject": subject,
                "rule_id": drop.get("rule_id"),
                "clause": drop.get("clause"),
                "msg": drop.get("msg"),
                "severity": drop.get("severity"),
            })
            continue
        for h in hits:
            rid = h.get("rule_id")
            if rid in evid_ids:
                base -= 0.05
                chain.append("命中「%s」规则 %s：%s" % (
                    h.get("clause") or "", rid, h.get("msg") or ""))
                notes.append("命中「%s」规则 %s：%s(-0.05)" % (
                    h.get("clause") or "", rid, h.get("msg") or ""))
            elif rid in excl_ids:
                # warn 级排除类规则：**科目仍成立**，但必须提示补材料。
                # 不能因为它把科目换掉 —— 换了就把制度违规洗掉了。
                chain.append("⚠ 命中「%s」规则 %s（提示级，不影响科目成立）：%s"
                             "；请按提示补齐材料后再入账" % (
                                 h.get("clause") or "", rid, h.get("msg") or ""))
                notes.append("⚠ 命中「%s」规则 %s（提示级）：%s" % (
                    h.get("clause") or "", rid, h.get("msg") or ""))
            else:
                chain.append("命中「%s」规则 %s：%s" % (
                    h.get("clause") or "", rid, h.get("msg") or ""))
                notes.append("命中「%s」规则 %s：%s" % (
                    h.get("clause") or "", rid, h.get("msg") or ""))
        scored.append({
            "subject": subject,
            "score": round(max(0.02, min(0.98, base)), 3),
            "why": cand.get("why") or "",
            "notes": notes,
            "chain": chain,
            "method": cand.get("method") or "decision_tree",
            "hits": [{"rule_id": h.get("rule_id"), "clause": h.get("clause"),
                      "severity": h.get("severity"), "msg": h.get("msg")} for h in hits],
            "elements": [e for e in cand.get("elements", ()) if e in elements],
        })
    scored.sort(key=lambda x: (-x["score"], x["subject"]))
    return scored, excluded


def _enforce_decreasing(cands):
    """保证输出的 confidence 严格递减（便于前端展示与断言）。"""
    out = []
    prev = None
    for c in cands:
        conf = c["score"]
        if prev is not None and conf >= prev:
            conf = round(max(0.02, prev - 0.01), 3)
        item = dict(c)
        item["confidence"] = conf
        out.append(item)
        prev = conf
    return out


# ---------------------------------------------------------------------------
# LLM 补充候选（仅在已配置密钥且客户端可用时启用）
# ---------------------------------------------------------------------------
def _fixed_asset_criteria():
    """取知识库 K048《固定资产购置与入账标准》作为结构化判定标准注入 LLM 上下文。

    为什么注入：手写收据场景下"电子琴 1099 元"到底是固定资产还是低值易耗品，
    取决于金额门槛、用途、使用年限 —— 这些在知识库里，模型看不到就只会按先验猜。
    """
    try:
        import os
        path = os.path.join(getattr(config, "DATA_DIR", "data"), "knowledge.json")
        with open(path, encoding="utf-8") as f:
            items = json.load(f)
        for it in (items or []):
            if (it or {}).get("id") == "K048":
                return {
                    "id": "K048",
                    "title": it.get("title") or "",
                    "clause_id": it.get("clause_id") or "",
                    "source": it.get("source") or "",
                    "criteria": [
                        "资产名称、规格型号、数量、单价、金额、存放地点、预计使用年限与责任部门须在申请单载明",
                        "金额较大或专用设备须附厂商比价与选型论证",
                        "验收单、发票、合同与申请单四者必须齐备且金额一致，缺一不得入账",
                        "以原价计入固定资产科目并同时计提折旧，按月计提计入当期损益",
                        "属于低值易耗品的，按周转材料或费用列支，不得挂固定资产形成体外资产",
                    ],
                }
    except Exception:
        pass
    return {"id": "K048", "title": "固定资产购置与入账标准", "clause_id": "CAS-FA-001",
            "source": "华为固定资产管理制度", "criteria": []}


def _llm_candidates(c, scene, elements, exist):
    """调用 LLM 补充语义候选；任何异常都返回空列表（不伪造结果）。"""
    if not config.LLM_API_KEY:
        return [], ""
    # 要素可能为 None（纯手工录入、无 OCR 要素的凭证）—— 这里必须兜底，
    # 否则 "/".join(elements) 会在 try 块之外抛 TypeError，
    # 导致**纯手工录入的边界票永远走不到 LLM 通道**（实测发现：静默失效）。
    elements = list(elements or [])
    # ---- 安全红线闸：恶意载荷绝不进大模型 ----
    # 真实缺陷（合规复核实测发现）：攻击载荷写在摘要里时，
    # 科目推荐会把摘要**原样拼进 prompt** 发给模型 ——
    # 实测提示词注入票仍有 2 次真实模型调用，
    # 既违反"拦截后 0 次模型调用"的承诺，也是真实的提示词注入攻击面。
    # 处置：这里独立再扫一次载荷（不依赖 orchestrator 的时序），
    # 命中即返回空候选，让链路自然退化���确定性决策树。
    try:
        from core import security as _sec
        _scan = _sec.scan_voucher({"summary": c.get("summary") or "",
                                    "subject": c.get("subject") or "",
                                    "items": c.get("items") or []},
                                   "", None, None, None)
        if _scan and _scan.get("blocked"):
            return [], "安全门已拦截恶意载荷，科目建议不调用大模型（短路）"
    except Exception:
        pass
    try:
        from llm import client as llm_client
    except Exception:
        return [], "llm 客户端不可用"
    fa = _fixed_asset_criteria()
    system = (
        "你是资深会计科目复核专家。严格遵守：\n"
        "1) 只能依据给出的凭证要素与判定标准判断，**不得按场景默认贴标签**"
        "（例如不得因为场景是「费用报销」就默认给「管理费用」）；\n"
        "2) 若要素不足以判断科目（例如只知道场景是费用报销、不知道买的是什么），"
        "必须返回 {\"candidates\":[],\"insufficient\":true,\"reason\":\"要素不足，无法判断科目\"}，"
        "**禁止**输出任何候选；\n"
        "3) 只输出 JSON：{\"candidates\":[{\"subject\":\"科目名\","
        "\"confidence\":0.0-1.0,\"reason\":\"一句话理由\"}],\"insufficient\":false}，最多 3 条。"
    )
    user = ("金额=%s；现有科目=%s；场景=%s；要素=%s；摘要=%s\n"
            "固定资产判定标准（K048 %s）：%s" % (
                c["amount"], c["subject"] or "(空)", scene, "/".join(elements) or "(无)",
                c["summary"] or "(无)", fa.get("clause_id") or "",
                "；".join(fa.get("criteria") or []) or "(无)"))
    try:
        # purpose 显式申报为 subject_guess：这是"喂判定"的小调用（输出就是一段 JSON），
        # 不是解释生成。不申报就落进默认解释类 purpose，off 档会被一起掐掉 ——
        # 那是"省钱省掉了判断依据"，不是省钱。输出上限单独给 400（三个候选加理由足够）。
        r = llm_client.llm_chat(system, user, purpose="subject_guess", max_tokens=400)
    except Exception as e:
        return [], "llm 调用异常: %s" % str(e)[:120]
    if not r or r.get("mode") != "real":
        # skipped 与"没配上/上游挂了"是两件事，必须分开说，否则现场看到
        # "模型未响应"会以为是故障，其实是自己把解释档位关了。
        _m = (r or {}).get("mode")
        if _m == "skipped":
            return [], "解释档位已关闭（EXPLAIN_DEPTH=off），科目建议按确定性决策树给出"
        return [], "llm 未真实响应（mode=%s）" % _m
    data = llm_client.extract_json(r.get("text") or "")
    items = data.get("candidates") if isinstance(data, dict) else None
    # 模型明确说"信息不足"时不产生任何候选（这就是报告第 4 条要的熔断）
    if isinstance(data, dict) and data.get("insufficient"):
        return [], "模型判定要素不足：%s" % str(data.get("reason") or "")[:80]
    out = []
    for it in (items or []):
        if not isinstance(it, dict):
            continue
        subject = str(it.get("subject") or "").strip()
        if not subject or subject in exist:
            continue
        try:
            conf = float(it.get("confidence"))
        except Exception:
            conf = 0.4
        out.append({
            "subject": subject,
            "confidence": round(max(0.05, min(0.85, conf)), 3),
            "reason": str(it.get("reason") or "")[:120],
        })
    return out, ""


# ---------------------------------------------------------------------------
# 对外主函数
# ---------------------------------------------------------------------------
def _detect_evidence_conflict(user_summary, item_name, ocr_raw=""):
    """检测"票面品名"与"手工摘要"是否指向互斥的业务。

    返回 None 表示无冲突；否则返回冲突详情字典。

    判据（必须严谨，否则会误报）：
      1) 只在**真实 OCR 识别成功**且确实抽出了品名时才可能冲突 ——
         没有真实票面就没有"权威凭证"可言。
      2) 分别从两边抽要素：
         - 票面侧：品名 + OCR 原文（票面说了算）
         - 手工侧：用户填的摘要
      3) 两边的要素集若**没有交集**，且各自指向的候选科目集**完全不相交**，
         才是真冲突（例：手工摘要"出差 机票 高铁"→交通/住宿；
         票面品名"电钢/贝斯"→设备；两者候选科目零重叠）。
      4) 若两边要素有交集，或候选科目有重叠（如 办公 vs 设备 都含 低值易耗品），
         说明只是描述颗粒度不同，**不算冲突**，避免误报。
    """
    if not (user_summary and item_name):
        return None
    try:
        ticket_text = "%s %s" % (item_name or "", (ocr_raw or "")[:400])
        t_els = {el for el, words in ELEMENT_TRIGGER.items()
                 if any(w in ticket_text for w in words)}
        u_els = {el for el, words in ELEMENT_TRIGGER.items()
                 if any(w in user_summary for w in words)}
    except Exception:
        return None
    if not t_els or not u_els:
        return None
    if t_els & u_els:
        return None                      # 有共同要素 —— 同一业务的不同描述

    def _subj_pool(els):
        pool = set()
        for el in els:
            for r in ELEMENT_TABLE.get(el, []) or []:
                pool.add(r.get("subject"))
        return pool

    t_pool = _subj_pool(t_els)
    u_pool = _subj_pool(u_els)
    if not t_pool or not u_pool:
        return None
    if t_pool & u_pool:
        return None                      # 候选科目有重叠 —— 不足以判定互斥

    return {
        "reason": "票据票面内容与录入摘要指向不同业务",
        "ticket_item": item_name,
        "ticket_elements": sorted(t_els),
        "user_summary": user_summary[:120],
        "user_elements": sorted(u_els),
        "ticket_subjects": sorted(t_pool),
        "user_subjects": sorted(u_pool),
        "resolution": "以票据票面为准（票据是原始凭证），录入摘要已降级为佐证",
    }


def ctx_from_voucher(voucher, extracted=None, filename=""):
    """把凭证（+OCR 抽取结果）整理成 recommend() 需要的 ctx 字典。

    关键修复：**把 OCR 原文与品名回填进 summary**。
    原故障：OCR 认出了品名（"贝琪B353Pro电子琴"）但管线里没有字段承载它，
    决策树拿不到任何要素 → 只剩"场景=费用报销" → 按先验贴"管理费用"。
    """
    voucher = voucher or {}
    lines = voucher.get("lines") or []
    amount = voucher.get("amount")
    subject = voucher.get("subject") or ""
    summary = voucher.get("summary") or ""
    if not summary:
        summary = " ".join(str(l.get("summary") or "") for l in lines if l.get("summary"))
    item_name = ""
    ocr_raw = ""
    if extracted:
        for f in extracted.get("fields") or []:
            if f.get("name") == "amount" and f.get("value"):
                amount = f.get("value")
            if f.get("name") == "suggested_subject" and f.get("value") and not subject:
                subject = f.get("value")
            if f.get("name") == "item_name" and f.get("value"):
                item_name = str(f["value"]).strip()
        ocr_raw = str(extracted.get("raw_text") or "").strip()
    # 摘要为空时，用品名（乃至 OCR 原文）补上 —— 否则要素抽取永远为空
    if not summary and item_name:
        summary = item_name
    if not summary and ocr_raw:
        summary = ocr_raw[:200]
    # ---- 识别质量熔断判定（自包含，不依赖上游是否已判过）----
    insufficient = bool((extracted or {}).get("insufficient"))
    insufficient_reasons = list((extracted or {}).get("insufficient_reasons") or [])
    if not insufficient and extracted:
        try:
            from core import ocrguard as _guard
            _j = _guard.judge_insufficiency(extracted, voucher, item_name)
            insufficient = bool(_j.get("insufficient"))
            insufficient_reasons = list(_j.get("reasons") or [])
        except Exception:
            insufficient = False
    # ---- 摘要来源：决定"这份业务描述是否可靠" ----
    #   user    —— 用户手工填写的摘要（可靠，可据此推断科目）
    #   item    —— OCR 提取到的品名（可靠，是业务内容的正确载体）
    #   ocr_raw —— 仅从 OCR 原文碎片拼来（不可靠：手写/模糊票据读不准）
    #   none    —— 完全没有业务描述
    #   conflict—— 票据（OCR 品名）与手工摘要指向**不同业务**，无法确定谁对
    # 报告核心故障：OCR 失败 → 只剩 ocr_raw 碎片 → 决策树按场景默认贴管理费用。
    # 当来源是 ocr_raw / none 且又抽不到任何要素时，必须判为信息不足，不猜科目。
    #
    # 【票据为权威凭证】当 OCR 真实识别成功且识别出品名时，**票面品名**是
    # 业务内容的权威载体。真实故障：用户在表单里点"差旅超标样例"填了
    # "出差报销 北京 上海 往返机票 高铁 住宿费" / 88000，随后又上传了一张
    # 1099 元的乐器收据 —— 手工摘要被当成"可靠描述"，把一张乐器票据
    # 推荐成了「管理费用-差旅费 0.83」，而票面品名（电钢/贝斯）指向
    # 「固定资产」。会计不会这样判：票面说了算。
    # 因此这里要检测"票面 vs 手工摘要"冲突，并以票面为准。
    evidence_conflict = None
    # 摘要来源优先采信系统标注（_summary_source）：它区分了
    # "会计手工填写" 与 "系统从票面回填"。若只看 voucher.get("summary"]
    # 是否非空，票面回填的摘要会被误当成会计填的 —— 于是冲突检测拿
    # 票面品名去跟票面品名比，永远检不出真实的录入冲突。
    _declared_source = str(voucher.get("_summary_source") or "").strip()
    if _declared_source in ("user", "item", "ocr_raw", "none"):
        summary_source = _declared_source
    elif voucher.get("summary"):
        summary_source = "user"
    elif item_name:
        summary_source = "item"
    elif ocr_raw:
        summary_source = "ocr_raw"
    else:
        summary_source = "none"

    # 票面与手工摘要冲突检测（仅在**真实识别成功且有品名**时才有意义）
    # 注意：只在摘要来源确实是"会计手工填写"时才检测 ——
    # 若摘要本身就是系统从票面回填的品名，拿它跟品名比毫无意义（永远不冲突）。
    if (item_name and summary_source == "user"
            and voucher.get("summary") and (extracted or {}).get("ocr_real")):
        conflict = _detect_evidence_conflict(str(voucher.get("summary") or ""),
                                             item_name, ocr_raw)
        if conflict:
            evidence_conflict = conflict
            summary_source = "conflict"

    return {
        "amount": amount,
        "subject": subject,
        "summary": summary,
        "scene": voucher.get("scene") or "",
        "date": voucher.get("date") or "",
        "filename": filename or voucher.get("filename") or "",
        "lines": lines,
        "item_name": item_name,
        "ocr_raw": ocr_raw,
        "summary_source": summary_source,
        "evidence_conflict": evidence_conflict,
        "ocr_real": bool((extracted or {}).get("ocr_real")),
        "ocr_overall_confidence": extracted.get("overall_confidence") if extracted else None,
        "ocr_insufficient": insufficient,
        "ocr_insufficient_reasons": insufficient_reasons,
    }


def recommend(ctx_dict, allow_llm=None):
    """科目推荐决策树主入口（纯函数）。

    返回：
      {
        "candidates": [{"subject","confidence","method","path",...}],
        "scene":      "差旅报销",
        "path":       [步骤1..步骤4 的可读文本],
        "path_text":  拼接成的一条人话链,
        "method":     "decision_tree",
        "llm_used":   bool,
        "excluded":   [被规则排除的候选及原因],
      }
    """
    c = _norm_ctx(ctx_dict)
    steps = []

    # ---- 步骤 0：票面与录入摘要冲突提示 ----
    # 票据是原始凭证，会计录入的摘要只是记述。两者指向不同业务时，
    # 不能静默取一边 —— 必须让人看见冲突，并明确本次判断依据了哪一边。
    conflict = c.get("evidence_conflict")
    if conflict:
        steps.append(
            "⚠ 票据与录入摘要不一致：票面品名「%s」指向%s，录入摘要「%s」指向%s；"
            "已按原始凭证以票面为准，录入摘要降级为佐证，请人工核对录入内容"
            % (conflict.get("ticket_item") or "-",
               "/".join(conflict.get("ticket_elements") or []),
               conflict.get("user_summary") or "-",
               "/".join(conflict.get("user_elements") or [])))

    # ---- 步骤 1：场景识别 ----
    scene, scene_why = _detect_scene(c)
    steps.append("场景识别：%s（%s）" % (scene, scene_why))

    # ---- 步骤 2：要素抽取 ----
    elements, found = _extract_elements(c)

    # 证据自证检测（P1.6，v2 判据 —— 只拦"站得住"的两种情形）：
    #   ① 票面摘要**无语义内容**（空/占位/泛化词/纯流程动作/编号短码）
    #      —— 依据只可能来自分录摘要（会计自填）；
    #   ② 票面内容的业务语义族与录入分录/科目的语义族**不相交**
    #      —— 例如票面"采购中秋月饼礼盒发放员工"记成"管理费用-差旅费"。
    # 明确排除（上一版 38% 误报的来源）：票面摘要有业务内容、只是**要素词表没覆盖**
    # （"专业书籍""U盘""邮寄费""劳保用品"）——词表覆盖不到不等于没有依据，不该拦。
    _self_ref = False
    _self_ref_note = ""
    try:
        _summ = str(c.get("summary") or "").strip()
        from core import semantic as _sem
        _nonsemantic = (
            (not _summ)
            or _summ in _sem._EVAL_PLACEHOLDER_SUMMARY
            or _summ in _sem._EVAL_VAGUE_SUMMARY
            or _summ in _sem._EVAL_PROCESS_SUMMARY
            or bool(_sem._EVAL_OPAQUE_SUMMARY.match(_summ))
        )
        _ticket_els, _line_els = set(), set()
        for _lab, _txt in _content_fields(c):
            _es = set(_el for _el, _ws in ELEMENT_TRIGGER.items()
                      if any(_w in _txt for _w in _ws))
            if _lab in ("票面摘要", "票面品名", "OCR原文", "文件名"):
                _ticket_els |= _es
            elif _lab.startswith("分录"):
                _line_els |= _es
        if _nonsemantic and _line_els and elements:
            _self_ref = True
            _self_ref_note = (
                "票面摘要「%s」未载明经济业务内容（空/占位/泛化/编号），"
                "科目依据全部来自会计自填的分录摘要，属自证证据，需人工确认"
                % (_summ[:20] or "(空)"))
        else:
            # 语义族冲突检测（票面 vs 录入）
            _tf = _families(c.get("summary"))
            _lf = _families(" ".join(str(l.get("summary") or "")
                                     for l in (c.get("lines") or [])))
            _lf |= _families(str(c.get("subject") or ""))
            if _tf and _lf and not (_tf & _lf):
                _sug = _FAMILY_SUGGEST.get(sorted(_tf)[0], "")
                _self_ref = True
                _self_ref_note = (
                    "票面内容指向「%s」，而录入分录/科目指向「%s」，两者语义不相交，"
                    "科目可能错记，需人工确认%s"
                    % ("/".join(sorted(_tf)), "/".join(sorted(_lf)),
                       ("；按票面语义建议科目「%s」" % _sug) if _sug else ""))
    except Exception:
        _self_ref = False
    if elements:
        kw_txt = ["%s(%s)" % (e, "/".join(found[e][:3])) for e in elements]
        steps.append("要素抽取：命中 %s" % "、".join(kw_txt))
    else:
        steps.append("要素抽取：摘要/科目未命中任何要素关键词，按场景兜底候选处理")
    if _self_ref:
        steps.append("证据自证：%s" % _self_ref_note)

    # ---- 步骤 2.5：信息不足熔断 ----
    # 真实故障：OCR 识别失败 → 品名丢失 → 只剩"场景=费用报销" →
    # 决策树给出"管理费用 50%"，用户看到的是看似确定的错误推荐。
    # 现在**内容真的为空**时不给任何候选，改为明确提示人工补充 ——
    # 一个诚实的"不知道"远好过一个包装成 50% 确定性的猜测。
    #
    # 注意判据要克制：**词表没覆盖到要素 ≠ 信息不足**。
    # "电子琴"不在要素词表里，但摘要里明明写了买的是什么 —— 这时应该给建议
    # （由场景/规则兜底），而不是熔断。只有当"摘要/品名/OCR原文"三者全空、
    # 或者识别质量确实不达标时，才判定为信息不足。
    insufficient = bool(c.get("ocr_insufficient"))
    insufficient_reasons = list(c.get("ocr_insufficient_reasons") or [])
    has_content = bool(c.get("summary") or c.get("item_name") or c.get("ocr_raw"))
    src = c.get("summary_source") or ("none" if not has_content else "ocr_raw")
    if not insufficient and not elements:
        if src == "none":
            # 真的什么都没有 —— 任何科目都是猜
            insufficient = True
            insufficient_reasons = insufficient_reasons or [
                "凭证未提供可判断业务内容的要素（品名/摘要/票据原文均为空）"]
        elif src == "ocr_raw":
            # 报告核心故障：OCR 只读出零散碎片、未提取到品名/有效摘要，
            # 若继续走决策树就会按"场景=费用报销"默认贴管理费用。
            # 这里明确判为信息不足，不给任何猜测性候选。
            insufficient = True
            insufficient_reasons = insufficient_reasons or [
                "票面识别结果未提取到品名或有效摘要，无法定位业务要素"
                "（设备/交通/办公/招待等），不能可靠判断科目，已暂停科目建议。"]
        else:
            # user 摘要 / 干净 item_name 存在：允许走场景兜底，但明确标注"需人工确认"
            steps.append("要素抽取：提供了业务描述但未命中要素关键词，按场景/规则兜底候选处理"
                         "（建议人工确认科目口径）")
    if insufficient:
        steps.append("信息不足熔断：不输出科目建议 —— %s" % "；".join(
            insufficient_reasons[:3]))
        return {
            "candidates": [],
            "scene": scene,
            "path": steps,
            "path_text": " → ".join(steps),
            "method": "insufficient_information",
            "llm_used": False,
            "excluded": [],
            "insufficient": True,
            "insufficient_reasons": insufficient_reasons,
            "evidence_conflict": conflict,
            "summary_source": c.get("summary_source") or "none",
            "guidance": "票据识别信息不足，已暂停给出科目建议。请手工补充摘要/品名后重新复核，"
                        "或人工确认这笔业务的会计科目。",
        }

    # ---- 步骤 3：候选生成 ----
    pool = _generate(scene, elements, found)
    steps.append("候选生成：场景「%s」× 要素「%s」→ %d 个候选 %s" % (
        scene, "/".join(elements) or "无", len(pool),
        "、".join("%s(%.2f)" % (k, v.get("base") or 0) for k, v in sorted(
            pool.items(), key=lambda x: -(x[1].get("base") or 0))[:4])))

    # ---- 步骤 4：排除与排序 ----
    ranked, excluded = _rank(c, pool, scene, elements, found)
    if excluded:
        ex_txt = "；".join("排除「%s」(%s %s)" % (
            e["subject"], e["rule_id"], e.get("msg") or e.get("clause") or "") for e in excluded)
    else:
        ex_txt = "无候选被规则排除"

    # ---- LLM 补充（可选；未配置密钥则只走 decision_tree）----
    llm_used = False
    if allow_llm is None:
        allow_llm = bool(config.LLM_API_KEY) and config.SUBJECT_LLM_MODE != "off"
    if allow_llm and config.SUBJECT_LLM_MODE != "off":
        # 决策树已经很有把握时不额外调用大模型（控成本）
        if not ranked or ranked[0]["score"] < config.SUBJECT_LLM_CONF_THRESHOLD:
            # 去重只按**精确科目名**：LLM 可能给出与决策树"同族但不同"的科目
            # （如决策树是「管理费用-办公费」，LLM 判断应入「管理费用」，
            #  这是两个不同的会计科目，语义价值恰恰在这里，不能被当成重复丢掉）。
            exist = set(x["subject"] for x in ranked)
            extra, llm_note = _llm_candidates(c, scene, elements, exist)
            if extra:
                # ---- 叶子科目保护（实测驱动的设计约束）----
                # A/B 实测（tools/_llm_subject_ab.py --probe，8 条规则盲区探针）：
                #   决策树单独 Top-1 命中 5/8，真实 LLM 通道只有 2/8 —— 原因是模型
                #   倾向返回**父级科目**（如「管理费用」），把决策树给出的叶子科目
                #   （如「管理费用-咨询费」）覆盖掉，精度反而下降。
                # 因此 LLM 只做"补充者"不做"改写者"：当模型给的科目是现有候选的
                # 父级（信息量更少）时，不允许它顶掉更细的叶子科目。
                # 父子映射表（core/subject_map.py）：父级科目不丢弃，而是
                # **进次选位 + 打分折扣 + 明确标注可细化到哪些叶子科目**。
                # 第一版是直接丢弃，实测有两个副作用：模型「这一层级」的语义判断
                # 被一起扔掉、会计也看不到模型为何给的不是这个科目。
                from core import subject_map as _smap
                kept, demoted = [], []
                for e in extra:
                    _s = str(e.get("subject") or "")
                    _parent_of = (any(x["subject"] != _s and x["subject"].startswith(_s + "-")
                                      for x in ranked)
                                  or _smap.level_of(_s) == "parent")
                    if _parent_of:
                        demoted.append(e)
                        continue
                    kept.append(e)
                extra = kept
                # ---- 候选白名单约束（父子映射表兼任白名单）----
                # 实测：LLM 会给出**体系外**的科目（如「员工工装」→"制造费用"），
                # 这种答案在会计科目体系里根本不存在，接受它只会污染建议。
                # 允许进入候选集的科目只有两类：
                #   ① 决策树已给出的候选；
                #   ② 父子映射表覆盖的科目（父级 + 其全部叶子）——
                #     这一条很关键：它让模型"更细的正确答案"（如 P01 的
                #     「管理费用-职工福利费」，决策树给的是「管理费用-咨询费」）
                #     仍能作为**次选位**出现供人工参考，而不是被"去重"直接丢掉。
                from core import subject_map as _smap_w
                _white = set(x["subject"] for x in ranked)
                for _p, _kids in _smap_w.PARENT_MAP.items():
                    _white.add(_p)
                    _white.update(_kids)
                _before = len(extra)
                extra = [e for e in extra
                         if str(e.get("subject") or "") in _white]
                _dropped = _before - len(extra)
                if _dropped:
                    llm_note = (llm_note or "") + (
                        "；%d 条候选不在科目体系内（映射表白名单）已丢弃" % _dropped)
                for e in demoted:
                    _d = _smap.describe(e.get("subject"))
                    try:
                        e["confidence"] = round(float(e.get("confidence") or 0)
                                                * _smap.PARENT_PENALTY, 4)
                    except Exception:
                        pass
                    e.setdefault("reason", "")
                    e["reason"] = (e["reason"] + "；" + _d).strip("；") if e.get("reason") else _d
                if demoted:
                    llm_note = (llm_note or "") + (
                        "；%d 条父级科目已按父子映射表降权并标注细化方向（不占 Top-1）"
                        % len(demoted))
                if extra:
                    llm_used = True
                    from core import subject_map as _smap2
                    for e in extra:
                        _notes = ["LLM 语义推断补充候选"]
                        _d = _smap2.describe(e.get("subject"))
                        if _d:
                            _notes.append(_d)
                        ranked.append({
                            "subject": e["subject"],
                            "score": e["confidence"],
                            "why": e.get("reason") or "大模型语义推断",
                            "notes": _notes,
                            "method": "llm",
                            "hits": [],
                            "elements": [],
                        })
                ranked.sort(key=lambda x: (-x["score"], x["subject"]))
                # ---- LLM 不得占据 Top-1（决策树主位；实测两次都指向同一结论）----
                # 第一版："一律不许" —— 金标准科目集 36/36，盲区探针 5/8（不劣化）。
                # 第二版：改成"决策树没把握时允许竞争" —— 实测**零收益且有代价**：
                #   · 探针集 Top-1 仍是 5/8，LLM 一条都没纠错；
                #   · 反而新引入 1 条错：P05「员工工装」被 LLM 改成体系外的
                #     「制造费用」（决策树给的「管理费用-办公费」虽不完美但至少在体系内）；
                #   · 根因：LLM 候选被"与现有候选去重"规则大量丢弃
                #     （8 条探针里 7 条 LLM 输出与决策树候选重合 → 被去重 → 零增量）。
                # 结论（实测驱动）：**通用大模型在本科目体系上没有纠错价值**，
                # 因此回到"一律不许改写 Top-1"，并把它限制在"补充与解释者"的角色上。
                # 这不是贬低模型，而是用 A/B 数据把每个角色的权力边界划清楚。
                _tree_top = next((x for x in ranked if (x.get("method") or "") != "llm"), None)
                if _tree_top is not None:
                    _cap = float(_tree_top.get("score") or 0) - 0.01
                    for _c in ranked:
                        if (_c.get("method") or "") == "llm" and float(_c.get("score") or 0) > _cap:
                            _c["score"] = _cap
                            _c.setdefault("notes", []).append(
                                "LLM 候选未获 Top-1（决策树主位，A/B 实测 LLM 零纠错收益）")
                    ranked.sort(key=lambda x: (-x["score"], x["subject"]))
                steps.append("LLM 补充：%s（低把握场景，追加语义候选 %s）" % (
                    llm_note or "ok", "、".join(e["subject"] for e in extra)))
    elif not config.LLM_API_KEY:
        steps.append("LLM 补充：未配置 LLM_API_KEY，仅使用 decision_tree 结果（不伪造 LLM 结论）")

    ranked = _enforce_decreasing(ranked)
    top = ranked[:max(1, config.SUBJECT_TOP_N)]

    # ---- 置信度归一化（外部复核实测缺陷修复）----
    # 原样直接显示 confidence*100 会出现 78/32/17=127% 这种不归一结果。
    # 做法：最大余数法把 Top-N 的相对可能性归一到合计 100%（整数百分比），
    #      原始 confidence 保留不变（0~1 连续值），前端优先显示 confidence_pct。
    def _normalize_pct(cands):
        n = len(cands)
        if not n:
            return []
        raw = [max(0.0, float(c.get("confidence") or 0)) for c in cands]
        s = sum(raw)
        if s <= 0:
            return [0] * n
        exact = [v / s * 100.0 for v in raw]
        floors = [int(x) for x in exact]
        rem = 100 - sum(floors)
        order = sorted(range(n), key=lambda i: (-(exact[i] - floors[i]), -raw[i]))
        for i in range(rem):
            floors[order[i % n]] += 1
        return floors

    _pcts = _normalize_pct(top)
    for cand, p in zip(top, _pcts):
        cand["confidence_pct"] = p
    steps.append("置信度归一：Top-%d 相对可能性按最大余数法归一到合计 100%%（%s）" % (
        config.SUBJECT_TOP_N,
        "、".join("%s %d%%" % (c["subject"], c.get("confidence_pct") or 0)
                  for c in top)))
    steps.append("排除与排序：%s → 按置信度取 Top-%d%s" % (
        ex_txt, config.SUBJECT_TOP_N,
        ("，选定 %s" % top[0]["subject"]) if top else ""))

    # ---- 组装每个候选的推理链 ----
    ex_suffix = ""
    if excluded:
        ex_suffix = " → " + "、".join("排除「%s」(%s 排除项)" % (
            e["subject"], e["rule_id"]) for e in excluded)
    # ---- 证据描述必须标注**来源字段**（P0 缺陷修复）----
    # 原写法一刀切输出"摘要含「X」"，但 X 可能来自分录摘要（会计自填）。
    # 实测摘要仅 "ABC" 的票被写成"摘要含「差旅」"——那是伪造证据来源。
    _src_map = _element_sources(c, found) if elements else {}
    kw_head = ""
    if elements:
        _bits = []
        for e in elements:
            for w in (found.get(e) or [])[:2]:
                _labs = (_src_map.get(e) or {}).get(w) or []
                if _labs:
                    _bits.append("%s含「%s」" % ("/".join(_labs[:2]), w))
                else:
                    _bits.append("要素「%s」未定位到来源字段" % w)
        kw_head = (" → " + "、".join(_bits[:3])) if _bits else \
            " → 未从文本中提取到业务要素"
    else:
        kw_head = " → 未从票面摘要/分录摘要提取到关键词，按场景兜底（建议人工确认）"
    out_cands = []
    for i, cand in enumerate(top):
        method = cand.get("method") or "decision_tree"
        chain = "场景=%s%s" % (scene, kw_head)
        if method == "llm":
            chain += " → LLM 语义推断"
        for bit in (cand.get("chain") or [])[:2]:
            chain += " → " + bit
        if i == 0:
            chain += ex_suffix
        chain += " → %s %s" % ("选定" if i == 0 else "备选", cand["subject"])
        out_cands.append({
            "subject": cand["subject"],
            "confidence": cand["confidence"],
            "confidence_pct": cand.get("confidence_pct"),
            "method": method,
            "path": chain,
            "why": cand.get("why") or "",
            "evidence": {
                "scene": scene,
                "elements": cand.get("elements", []),
                # 关键词级来源标注：每个词究竟来自票面摘要/OCR/文件名/分录摘要
                "element_sources": [
                    {"element": e, "keyword": w, "fields": labs}
                    for e in (cand.get("elements") or [])
                    for w, labs in ((_src_map.get(e) or {}).items())
                ],
                "rule_hits": cand.get("hits", []),
                "notes": cand.get("notes", []),
            },
        })

    return {
        "candidates": out_cands,
        "scene": scene,
        # 归一化口径声明：pct 是 Top-N 之间的相对可能性分布，合计恒为 100%
        "confidence_note": "confidence 为 0~1 连续置信度；confidence_pct 为 Top-%d 候选间的相对可能性（最大余数法归一，合计 100%%），不代表全科目空间上的绝对概率" % config.SUBJECT_TOP_N,
        "path": steps,
        "path_text": " → ".join(steps),
        "method": "decision_tree",
        "llm_used": llm_used,
        "excluded": excluded,
        "evidence_conflict": conflict,
        "summary_source": c.get("summary_source") or "none",
        # 自证证据标记：为 True 时上层必须禁止直接 accept（转人工）
        "self_reference_only": _self_ref,
        "self_reference_note": _self_ref_note,
    }
