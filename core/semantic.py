"""
core/semantic.py —— 语义常识层（规则之外、但需要业务常识才能发现的问题）。

这些判断 21 条刚性规则管不到（规则只能表达"字段满足某条件"），
但一个有经验的会计一眼就能看出不对，例如：
  摘要写“设备采购款共计 4.8 万元”、金额栏却只有 4800 元（单位混淆）；
  摘要写“客户用餐（含礼品）”、科目却是管理费用-差旅费（科目错配）；
  借贷相等但同一凭证混用两种币种却没有任何汇率折算（多币种未折算）。

原来这段逻辑写在评测脚本里，导致"评测能答对、线上会放行"。
现已抽出为生产可用模块：RuleKeeper 会把它作为语义层命中并入 ctx.rule_hits
（打标 semantic_derived=True），评测脚本通过别名复用同一实现。
"""
import datetime
import os
import re
import threading


def _ref_date():
    """业务期终点（判定"未来入账"的基准日）。

    原先硬编码为 "2024-12-31"，后果是 2025 年以后的**每一张真实凭证**
    都被判成"晚于业务期终点 30 天以上"，SEM-FUTURE 对线上全量流量恒定
    命中——这是线上最大的假阳性来源，也是评测集能过、真实调用过不了的
    典型原因（评测集用的是同一批 2024 年样例）。

    线上取当天；需要冻结回放某个会计期末时，用环境变量 VT_REF_DATE 指定，
    例如 VT_REF_DATE=2024-12-31。
    """
    v = os.environ.get("VT_REF_DATE")
    if v:
        return v
    return datetime.date.today().isoformat()


# 兼容旧的模块级引用；判定逻辑走 _ref_date()，避免进程长期运行后日期过期
_EVAL_REF_DATE = _ref_date()
# 单笔审批限额（R002 条款）与"顶格/贴限"形态下限。
_EVAL_SINGLE_LIMIT = 5000.0
_EVAL_NEAR_LIMIT = 4800.0
# 记账日期超出基准日的门槛（天）：>30 天需复核，>365 天属明显未来入账。
# 记账日期晚于基准日即需人工复核：未来日期入账（含提前制单、期间录错）
# 不属于可直接放行的正常业务。原 30 天阈值会让「24 天后入账」整张放行
# （留出集 H19 实测 accept），故改为 0，即 ahead >= 1 天一律提示。
_EVAL_FUTURE_WARN_DAYS = 0
_EVAL_FUTURE_REJECT_DAYS = 365
# 业务发生日与记账日的跨期门槛（天）：>90 天需复核，>365 天属严重错期。
_EVAL_SPAN_WARN_DAYS = 90
_EVAL_SPAN_REJECT_DAYS = 365
# 无说明负数分录占凭证金额的比例门槛：达到该比例视为重大错账。
_EVAL_NEG_REJECT_RATIO = 0.50
# 大额标的关键词与其金额下限（低于该值即金额与标的规模不符）。
_EVAL_BIG_ITEM_WORDS = ("服务器", "生产设备", "大型设备", "机房设备")
_EVAL_BIG_ITEM_MIN = 4000.0
# 可拆分的服务类支出关键词（金额贴近限额时的拆分嫌疑）。
_EVAL_SPLITTABLE_WORDS = ("服务", "咨询", "推广", "培训", "安装", "调试", "维保", "运维")
# 金额栏与分录合计/摘要金额的偏离门槛（倍）。
_EVAL_SCALE_WARN = 2.0
_EVAL_SCALE_REJECT = 10.0
# 短期会话中同类形态重复出现的门槛（次）。
_EVAL_REPEAT_THRESHOLD = 3
# 金额小于 1 元：必为量纲（元/分）或小数点错录。
# ---------------------------------------------------------------------------
# 语义规则 → 准则编号映射（core/semantic.py）
#
# 为什么需要：语义规则此前只有中文 clause 描述，没有 clause_id，导致
#   ① 命中的结果无法追溯到具体准则条目；
#   ② Tutor 讲解只能退而引用"知识检索的第一条"，出现
#     「贴限规避审批」的票引用《预算外支出与超预算审批》这种文不对题
#     （H4 表述幻觉，抽检实测发现，已修复）。
# 现在每条语义命中都能带上真实存在的准则编号（均来自 data/knowledge.json，
# 73 条准则知识库），讲解即可引用"本票直接依据"。
# 留空表示知识库中暂无直接对应条目 —— 此时讲解会诚实降级为
# "未找到与本票直接对应的准则条目"，而不是引用一条不相关的准则。
# ---------------------------------------------------------------------------
_SEM_CLAUSE = {
    "SEM-PLACEHOLDER": "CAS-INV-001",   # 发票要素合规
    "SEM-VAGUE": "CAS-INV-001",
    "SEM-OPAQUE": "CAS-INV-001",
    "SEM-PARTIAL": "CAS-INV-001",
    "SEM-PROCESS": "CAS-INV-001",
    "SEM-SUBYUAN": "",                  # 金额量纲：知识库暂无直接条目
    "SEM-MAGNITUDE": "",
    "SEM-CAPEX": "CAS-OFF-001",        # 办公用品与低值易耗品报销（资本性支出边界）
    "SEM-NEARTOP": "CAS-BUD-003",      # 预算外支出与超预算审批（含"不得拆分规避审批"）
    "SEM-NEGATIVE": "CAS-INV-002",     # 红字发票对应原凭证
    "SEM-SIGN": "CAS-BAL-001",         # 借贷平衡
    "SEM-PERSONAL": "CAS-OFF-002",     # 业务招待以外的对外费用支付边界
    "SEM-PERSONAL-CAT": "CAS-OFF-002", # 品名属个人/家庭消费品类（须人工确认是否剔除）
    "SEM-REDPACKET": "CAS-INV-001",    # 红包/转账类支出无票据无事由（发票要素合规）
    "SEM-TAXMODE": "CAS-INV-001",      # 发票要素合规（价税关系）
    "SEM-NOREDOC": "CAS-INV-002",
    "SEM-FUTURE": "",                  # 记账日期落在未来：暂无直接条目
    "SEM-PERIOD": "CAS-RCP-001",       # 报销时限3个月
    "SEM-SCALE": "CAS-BAL-001",
    "SEM-CURRENCY": "",                # 多币种未折算：暂无直接条目
    "SEM-FX": "",
    "SEM-DIRECTION": "CAS-BAL-001",
    "SEM-DUP-INVOICE": "CAS-INV-003",  # 重复报销
    # 记忆派生（M1–M4）：统计性派生，不是准则条款，故不给 clause_id
    "MEM-SUBJECT": "",
    "MEM-AMOUNT": "",
    "MEM-SPLIT": "",
    "MEM-REPEAT": "",
}

_EVAL_SUB_YUAN = 1.0
# 极小金额阈值（P2-8）：低于 0.1 元视为角分级零星，warn 降级为 info 或直接豁免
_EVAL_SUB_YUAN_EXEMPT = 0.1
# 摘要中明示零星/角分的关键词 —— 命中则直接豁免小额量纲检查
_EVAL_TINY_AMOUNT_WORDS = ("零星", "角分", "分厘", "找零", "几分", "一分钱", "毫厘")
# 占位摘要词表（不算有效业务摘要）。
_EVAL_PLACEHOLDER_SUMMARY = {"", "x", "X", "无", "待补", "-", "—", "待定",
                             "未知", "n/a", "N/A", "测试", "暂无", "／", "/"}
# 红字/负数分录的合规说明关键词（出现即视为已说明冲销事由）。
_EVAL_NEG_EXPLAIN = ("冲销", "红字", "退款", "退回", "作废", "折让", "红字冲销")
# 资金流向词（用于"借贷方向一致性"判定，只看资金类科目所在行的对手方分录）：
#   流入（收到/存入/收讫）：资金类科目应在借方（银行存款增加）
#   流出（付款/支付/转账/汇款）：资金类科目应在贷方（银行存款减少）
# 注意："收款"不列入流入词，因其是"其他应收款"的子串，会造成误判。
# --- 个人消费品类黑名单（SEM-PERSONAL-CAT，v3.7.3 新增；v3.7.5 按真实票据扩充）---
# 来源：2026-11-28 第四批真实票据盲测——43 张电子发票含母婴/服饰/个护/健身品类，
# 统一填"管理费用-办公费"后 43/43 全部放行。原 SEM-PERSONAL 只认「家庭/个人/自用」
# 这类**摘要自述**词，员工混报时不会写"这是我个人买的"，所以真实数据上 0 命中。
# 这里按**品名→品类**判定：品名落在几乎不可能是办公用途的品类即 warn 转人工。
# 刻意不收录的词（都会在真实办公报销里出现，收了就是误报）：
#   超市/购物中心/便利店（买办公用品的渠道，不是品类）；
#   零食/饮料（办公室茶歇是合法办公费，第二批盲测 #1 即汇总零食报销，判通过正确）；
#   牙膏/香薰/洗发水（办公洗手间与个人洗护无法凭品名区分）。
# 以上未收录项属已知残余盲区，在材料中如实披露，不冒充已覆盖。
_EVAL_PERSONAL_CATEGORIES = (
    ("母婴用品", ("纸尿裤", "拉拉裤", "奶瓶", "奶嘴", "奶粉", "婴儿湿巾", "婴儿",
                "婴幼儿", "宝宝", "纸尿片", "尿不湿", "学步车", "安全座椅", "儿童餐椅",
                "儿童零食", "儿童玩具", "儿童服装", "儿童牙膏", "童装",
                # v3.7.5：真实票据补充（两会计一致判 reject）
                "儿童吸管杯", "儿童洗澡架", "婴标", "英氏婴幼儿面条")),
    ("美妆护肤", ("面膜", "口红", "精华液", "眼影", "粉底", "香水", "彩妆", "护肤品",
                "化妆", "乳液", "爽肤水", "防晒霜", "指甲油", "美妆", "洗面奶",
                "护手霜", "沐浴露", "身体乳",
                # v3.7.7：电子发票税务分类原值（*美容护肤品*xxx 里的类别）
                "美容护肤", "美容护肤品", "化妆品",
                # v3.8.0 会计定标补录：个人洗护类
                # 注：「日用杂品」不在这一档——它横跨办公耗材与个人用品，
                # 改为下面 _EVAL_NONBUSINESS_BY_SUBJECT 按科目区分。
                "口腔清洁护理品", "洗护用品", "洗涤剂",
                # v3.7.5：真实票据补充
                "唇蜜", "洁面乳", "护发素", "养发乳", "洗发水", "洗脸巾")),
    ("服装鞋帽", ("服装", "T恤", "t恤", "衬衫", "牛仔裤", "连衣裙", "外套",
                "运动鞋", "皮鞋", "羽绒服", "卫衣", "内衣", "袜子", "帽子", "皮带",
                "钱包", "箱包", "背包", "风衣", "大衣", "西裤", "短袖", "长袖",
                # v3.7.5：真实票据补充
                "半身裙", "吊带", "打底裤", "连裤袜", "袜套", "拖鞋", "档发", "假发")),
    ("健身娱乐", ("健身卡", "健身", "瑜伽", "会员卡", "电影票", "KTV", "游戏点卡",
                "游乐园", "景区门票", "滑雪", "溜冰", "按摩", "美容美发", "美甲",
                "剧本杀", "网吧")),
    ("小家电/养生", ("养生壶", "电饭煲", "空气炸锅", "破壁机", "吹风机", "电动牙刷",
                  "剃须刀", "加湿器", "电吹风", "挂烫机", "豆浆机")),
    # v3.7.5：真实票据（111 张双人盲标）暴露的三类缺口
    ("家纺日用", ("被子", "被套", "床上用品", "洗衣液", "香薰机", "精油",
                "砂锅", "炒锅", "保鲜盒")),
    # 【v3.8.0】按第三方会计定标补的税务分类。
    # 依据：56 条分歧票由会计 C 定标，其中 9 张系统误放行，
    # 税务分类分别为 乳制品×3 / 方便食品×2 / 调味品 / 焙烤食品 / 印刷品 / 口腔清洁护理品；
    # 会计理由统一为「家庭食品/个人洗护，与经营无关」。这 6 个分类原表一个都没收录。
    ("食品保健", ("果粒酸奶", "轻食", "七日全餐", "鳕鱼", "肉桂粉",
                "护眼喷雾", "蜂胶", "食品支出", "零食有鸣",
                "罐头", "谷物加工品",
                # v3.8.0 会计定标补录
                "乳制品", "方便食品", "调味品", "焙烤食品", "熟肉制品", "植物加工品")),
)
# 【v3.7.4 误伤修复】"皮带" 这类词本身就横跨个人用品与工业物料：
# 「皮带/腰带」是服饰，「传动皮带/输送皮带/三角皮带/同步带」是设备耗材。
# 办公/设备报销里出现机械皮带是常态，按词直接拉黑会把正常的设备维护票
# 判成个人消费混报。故对该词加工业语境豁免（见 SEM-PERSONAL-CAT 判定处）。
_EVAL_INDUSTRIAL_AMBIGUOUS = ("皮带",)

# --- 按科目区分「无经营实质」的个人消费品（SEM-NONBUSINESS，v3.8.0）---
# 口径来源：56 条分歧票的第三方定标（会计 C）。同一件东西，记进哪个科目，
# 结论不一样：
#   *调味品* 记 职工福利费 -> flag（食堂用料，补入库领用即可）
#   *调味品* 记 业务招待费 -> reject（招待客人用的调料不是经营支出）
#   *口腔清洁护理品* 记 职工福利费 -> reject（牙膏牙刷不是集体福利，是某个人的）
#   图书 记 职工教育经费，但买的是童书 -> flag（非专业资料，用途存疑）
# 这三条的共同点是：**品类本身不能定论，要结合科目与用途**。
# 所以单独成条，不复用 SEM-PERSONAL-CAT（那条只认品类）。
# (科目关键词, 品名关键词, 提示语)
_EVAL_NONBUSINESS_BY_SUBJECT = (
    ("职工福利", ("调味品", "日常食用", "食用油", "酱油", "大米", "面粉"),
     "家庭食品记入职工福利费，无食堂用工记录，不构成集体福利"),
    ("业务招待", ("调味品", "日常食用", "食用油", "酱油"),
     "调味品记入业务招待费，不构成经营招待支出"),
    ("办公费", ("调味品", "日常食用", "食用油"),
     "调味品记入办公费，与办公用途不符"),
    ("职工福利", ("口腔清洁护理品", "洗护用品", "牙膏", "洗发水", "沐浴露", "香皂",
                # 日用杂品横跨办公耗材与个人用品：记办公费可能是纸品文具，
                # 记职工福利费就只能是发给个人的东西（定标票 RO038 保温杯吸管嘴）。
                "日用杂品"),
     "牙膏/洗护/日用杂品属个人消费品，不属集体福利，与经营无关"),
)
# 童书：职工教育经费只认专业/继续教育资料。母婴童书品牌是强提示。
_EVAL_CHILDBOOK_BRANDS = ("小彼恩", "点读", "绘本", "童书", "亲子读物", "幼儿园",
                          "儿童读物", "小达人", "洪恩", "斑马")# 这些词说明是工业/设备场景，品类词不作为个人消费依据
_EVAL_INDUSTRIAL_WORDS = ("设备", "机械", "机床", "生产", "输送", "传动", "电机", "机台",
                          "维修", "配件", "耗材", "零件", "机组", "皮带轮")
# 这些词说明是**集体/经营用途**，品类词不能再按个人消费判（v3.8.0）。
# 依据：定标票里「调味品记职工福利费」判 reject 的理由是"无食堂用工记录"，
# 反过来说明**有食堂记录的就是合法支出**；工装同理由劳动保护费列支。
_EVAL_COLLECTIVE_WORDS = ("食堂", "员工餐", "职工餐", "团餐", "配餐", "后厨", "餐厅",
                          "工装", "工作服", "制服", "劳保", "劳动保护", "安全帽", "防护")
# 红包/转账类支出：无发票、无事由是个人性质支出高发形态（第一批盲测 #2/#7 放行）
_EVAL_REDPACKET_WORDS = ("红包", "群红包", "微信红包", "抢红包", "发红包")
# 这些词出现说明摘要已写明事由，不再按"无事由"处理
_EVAL_REDPACKET_REASON_WORDS = ("中秋", "端午", "春节", "团建", "年会", "员工", "客户",
                                "慰问", "奖励", "婚丧", "礼金", "节日", "开工", "抽奖", "尾牙")

_EVAL_INBOUND_WORDS = ("收到", "存入", "收讫", "入账收款")
_EVAL_OUTBOUND_WORDS = ("付款", "支付", "转账", "汇款", "付汇")
# 资金类科目关键词：定位"资金方"分录。
_EVAL_CASH_ACCOUNTS = ("银行存款", "库存现金", "现金", "其他货币资金", "结算户")
# 摘要关键词 -> 规范会计科目（受控词表，用于校验记忆反推结果与业务语义是否一致）。
_EVAL_CANONICAL_SUBJECT = {
    "服务器": "固定资产", "电脑": "固定资产", "设备": "固定资产", "打印机": "固定资产",
    "硬件": "固定资产", "空调": "固定资产", "网络设备": "固定资产",
    "差旅": "管理费用-差旅费", "机票": "管理费用-差旅费", "住宿": "管理费用-差旅费",
    "火车": "管理费用-差旅费", "出差": "管理费用-差旅费",
    "招待": "管理费用-业务招待费", "餐饮": "管理费用-业务招待费", "宴请": "管理费用-业务招待费",
    "会议": "会议费", "会务": "会议费",
    "培训": "职工教育经费", "工资": "应付职工薪酬", "社保": "应付职工薪酬",
    "租赁": "管理费用-租赁费", "房租": "管理费用-租赁费", "物业": "管理费用-租赁费",
    "交通": "交通费", "加油": "交通费", "打车": "交通费",
    # 职工福利类（第四轮复核指出：月饼/礼盒/体检/聚餐这类词表外业务无法识别，
    # 导致"月饼记差旅费"这类错记被放行；补齐后既能识别，也能与人工纠正对接）
    "福利": "管理费用-职工福利费", "礼品": "管理费用-职工福利费",
    "礼盒": "管理费用-职工福利费", "月饼": "管理费用-职工福利费",
    "员工福利": "管理费用-职工福利费", "体检": "管理费用-职工福利费",
    "工装": "管理费用-职工福利费", "聚餐": "管理费用-职工福利费",
    "保险": "管理费用-保险费", "手续费": "财务费用-手续费",
    "借款": "其他应收款", "备用金": "其他应收款",
    "材料": "原材料", "备件": "原材料",
    "利息": "财务费用", "手续费": "财务费用",
}
# 明确的资本性支出关键词：这类标的记入费用科目属科目错配（"设备/硬件"等模糊词不在此列，
# 需依赖租户记忆口径反推）。
_EVAL_CAPEX_WORDS = ("服务器", "电脑", "计算机", "打印机", "空调", "机柜", "网络设备", "生产设备")
# 费用类科目（资本性支出误记入这些科目即科目错配）。
_EVAL_EXPENSE_SUBJECTS = ("管理费用", "销售费用")
# 泛化摘要词表：有金额但无任何可识别经济业务内容（与"纯流程动作"词表互斥）。
_EVAL_VAGUE_SUMMARY = {"费用", "其他", "往来", "款项", "支出", "开支"}
# 纯流程动作摘要词表：只写了"做报销/走支付"这类动作，未写业务对象。
_EVAL_PROCESS_SUMMARY = {"报销", "支付", "付款", "转帐", "转账", "过账", "入账", "走账"}
# 外币等额入账判定的金额下限与"已折算"信号词。
_EVAL_FX_MIN = 1000.0
_EVAL_FX_WORDS = ("汇率", "折算", "折合", "折人民币", "本位币")
# "无实质内容"摘要形态：纯编号/短代码（如 "01"、"A"、"x2"）。
_EVAL_OPAQUE_SUMMARY = re.compile(r"^[0-9A-Za-z]{1,3}$")
# "关口金额"判定：金额为整千/整百，常见于按固定模板填报的重复报销。
_EVAL_ROUND_AMOUNT = 1000.0
# 摘要中显式金额（如"共计 48000 元"、"4.8 万元"）与发票号的识别。
# 单位换算：万元 x10000、千元 x1000、元/圆 x1；未写单位时按元计。
_EVAL_TEXT_AMOUNT = re.compile(r"(\d+(?:\.\d+)?)\s*(万元|千元|万|千|元|圆)")
_EVAL_TEXT_AMOUNT_SCALE = {"万元": 10000.0, "万": 10000.0, "千元": 1000.0,
                          "千": 1000.0, "元": 1.0, "圆": 1.0}
# 住宿单价形态：摘要载明「每晚/单晚/一晚 XX 元」时，提取出的是单价而非总额（P1-2）。
_EVAL_PER_NIGHT = re.compile(r"(每晚|单晚|一晚|元/晚|元／晚)")
# 晚数形态：「3 晚」「共3晚」「住3晚」；中文数字晚数不识别，交由 options.nights。
_EVAL_NIGHTS = re.compile(r"(\d+)\s*晚")
_EVAL_INVOICE_NO = re.compile(r"(?:发票号|发票号码|票号)\s*[:：]?\s*([A-Za-z0-9\-]{4,})")
# 红字冲销必须可追溯：原凭证/单据号的识别。
_EVAL_ORIG_DOC_NO = re.compile(r"(?:原凭证|原始凭证|凭证号|凭证编号|单据号|原单据|原发票)")
# 群体共性提权升级为"必须拒识"的门槛：权重系数与支持度同时达标才升级。
_EVAL_BOOST_ESCALATE_FACTOR = 1.30
_EVAL_BOOST_ESCALATE_SUPPORT = 20
# 记忆层消融开关（True=hybrid 接入记忆层；False=仅语义层）。用于量化记忆层的增量价值。
_EVAL_MEMORY_ENABLED = True
# 评测期间用于隔离租户指纹的固定盐：仅在评估窗口内临时生效，结束后恢复。
_EVAL_SALT = b"vt-eval-isolated-tenant-salt-0001"
_EVAL_MEM_LOCK = threading.RLock()


def _eval_text(v):
    """凭证文本：顶层 summary + 各分录 summary 拼接（用于语义判定）。

    v3.8.0：可选拼入开票方名称（seller）。它是"买了什么"的旁证——
    同一张「*印刷品*图书」，开票方是母婴公司还是教育出版社，用途完全不同。
    只在调用方显式提供时使用，不改变原有判定输入。
    """
    parts = []
    if v.get("summary"):
        parts.append(str(v.get("summary")))
    for l in v.get("lines") or []:
        parts.append(str(l.get("summary") or ""))
    if v.get("seller"):
        parts.append(str(v.get("seller")))
    return " ".join(parts)


def _eval_parse_date(s):
    try:
        return datetime.date.fromisoformat(str(s)[:10])
    except Exception:
        return None


def _eval_days(a, b):
    """b - a 的天数；解析失败返回 None。"""
    da, db = _eval_parse_date(a), _eval_parse_date(b)
    if da is None or db is None:
        return None
    return (db - da).days


def _eval_hit(rule_id, severity, weight, msg, clause="", clause_id=None,
              advisory=False):
    """构造一条派生命中（结构与规则命中一致，便于仲裁层统一处理）。

    clause_id 缺省时按 _SEM_CLAUSE 映射自动补齐 —— 让每条命中都能追溯到
    具体准则条目，讲解才能引用"本票直接依据"而不是检索到的相关条目。

    advisory=True 表示**只作提示、不参与判定**：
    用于 MEM-SPLIT / MEM-REPEAT 这类"由近 20 条滚窗统计得出"的信号。
    滚窗统计会让同一张票的结论随"之前提交过什么"而改变（外部复核实测：
    同一张高铁票，第一次 flag 0.669、插入 6 张无关票后再交 accept 0.831），
    这直接违反系统"确定性引擎、可复现"的立身之本。
    因此它们保留在命中列表与审计链里供会计参考，但不再影响加权投票与仲裁。
    """
    if clause_id is None:
        clause_id = _SEM_CLAUSE.get(rule_id, "")
    h = {"rule_id": rule_id, "tier": "L4", "clause": clause or rule_id,
         "clause_id": clause_id or "",
         "severity": severity, "msg": msg, "weight": weight, "version": 1,
         "derived": True}
    if advisory:
        h["advisory"] = True
        h["advisory_reason"] = "顺序相关的滚动统计信号，仅作提示，不参与判定投票"
    return h


# ---------------------------------------------------------------------------
# 资金行 / 往来结算行判定（用于 SEM-PARTIAL 的豁免口径）
#
# 为什么需要这个函数：记账凭证的摘要要写明的是**经济业务内容**（谁+做了什么+多少钱），
# 而银行存款、库存现金、应付账款这些科目只是"对方科目"，承载的是资金流向与结算关系，
# 本身没有业务内容可写。把它当成"要素缺失"去 warn，等于每一张规范的
# 「借 管理费用 / 贷 银行存款」都会被报一次 —— 这不是制度严格，是判据没分主营业务行和资金行。
#
# 反过来的风险同样真实：如果只要"贷方空行"就一律豁免，那"借 [空] / 贷 银行存款"
# 这种真正漏写业务摘要的票也会被放过。所以这里只认**证据**，分三档：
#   ① 强证据：行上声明了科目（subject/account/account_name/account_code），
#      且科目落在资金类或往来结算类 -> 豁免；
#   ② 弱证据：结构推断 —— 该行是所在方向的唯一行、金额等于对手方合计、
#      且对手方每行都写了有效业务摘要 -> 豁免（同时记 exempt_rows 留痕）；
#   ③ 无证据：不豁免，照常计入缺失。
# 第 ② 档之所以可信：两栏式记账里"一笔业务对一笔资金"是标准形态，业务内容已由
# 对手方分录承载；若对手方也有缺失，条件不成立，两侧都会被计入。
# ---------------------------------------------------------------------------
# 资金类科目（对方科目，承载资金流向）
_EVAL_FUND_SUBJECTS = ("银行存款", "库存现金", "现金", "其他货币资金", "结算户",
                       "第三方支付", "支付宝", "微信")
# 往来结算类科目（承载债权债务关系，摘要由业务分录承载）
_EVAL_SETTLE_SUBJECTS = ("应付账款", "应收账款", "预付账款", "预收账款",
                         "其他应收款", "其他应付款", "应付职工薪酬", "应交税费",
                         "应付票据", "应收票据")
# 这些场景下"唯一平衡行即结算行"的结构推断不成立（内部结转/调整不经过资金）。
_EVAL_NO_SETTLE_SCENES = ("adjust", "transfer", "调整", "结转", "计提", "转账")


def _eval_line_account(line):
    """取分录行上声明的科目名（不读 summary —— 摘要为空才是待判定的情形）。"""
    for k in ("subject", "account_name", "subject_name", "account"):
        val = line.get(k)
        if val:
            s = str(val).strip()
            if s:
                return s
    return ""


def _is_fund_line(line, lines, debit, credit, scene=""):
    """判定一条"摘要缺失"的分录是否属于资金/往来结算行（可豁免摘要缺失）。

    返回 (exempt, reason)：
      exempt=True  -> 豁免，reason 说明依据（写进 exempt_rows 留痕）；
      exempt=False 且 reason 非空 -> 不豁免，但该行形态可疑为结算行，reason 作为
                                     「建议补录科目」的提示拼进文案；
      exempt=False 且 reason 为空 -> 普通业务行缺失，按原口径计入。

    为什么只认"已声明科目"这一档证据：
      两栏式记账里「借 业务 / 贷 [空]」和「借 [空] / 贷 银行存款」在结构上完全同形
      （都是唯一平衡行），只靠借贷金额不可能区分谁是资金行。若按结构一律豁免，
      「借方业务摘要漏写」这种真缺陷也会被放过。所以只有行上真的声明了资金/往来
      科目时才豁免；没有声明就照常计入，并在文案里提示补录科目即可豁免。
    """
    line = line or {}
    # ① 强证据：行上声明了科目
    acct = _eval_line_account(line)
    if acct:
        if any(k in acct for k in _EVAL_FUND_SUBJECTS):
            return True, "科目「%s」为资金类，摘要由对手方业务分录承载" % acct
        if any(k in acct for k in _EVAL_SETTLE_SUBJECTS):
            return True, "科目「%s」为往来结算类，摘要由对手方业务分录承载" % acct

    # ② 无科目声明：只给提示，不豁免
    hint = _unlabeled_balance_row(line, lines, scene)
    return False, hint


def _unlabeled_balance_row(line, lines, scene=""):
    """结构上是否是"唯一平衡行"（无科目声明时的补录提示，不用于豁免）。

    成立条件：本行是所在方向唯一有金额的行、金额等于对手方合计、对手方每行都写了
    实质业务摘要。满足时它很可能就是资金结算行 —— 但仍需用户补录科目才能确认，
    所以这里只产出提示文案，不改变判定。
    """
    if str(scene or "").strip() in _EVAL_NO_SETTLE_SCENES:
        return ""
    d = float((line or {}).get("debit") or 0)
    c = float((line or {}).get("credit") or 0)
    if d <= 0 and c <= 0:
        return ""
    side = "debit" if d > 0 else "credit"
    other = "credit" if d > 0 else "debit"
    if len([l for l in (lines or []) if float(l.get(side) or 0) > 0]) != 1:
        return ""
    opp = [l for l in (lines or []) if l is not line]
    if not opp:
        return ""
    if abs(sum(float(l.get(other) or 0) for l in opp) - max(d, c)) > 0.01:
        return ""
    for l in opp:
        t = str(l.get("summary") or "").strip()
        if t in _EVAL_PLACEHOLDER_SUMMARY or _EVAL_OPAQUE_SUMMARY.match(t) \
                or t in _EVAL_VAGUE_SUMMARY or t in _EVAL_PROCESS_SUMMARY:
            return ""
        if _eval_line_account(l) and any(k in _eval_line_account(l)
                                         for k in _EVAL_FUND_SUBJECTS + _EVAL_SETTLE_SUBJECTS):
            return ""
    return ("该行为%s唯一平衡行（%.2f 元 = 对手方合计），疑为资金/往来结算行；"
            "补录科目后可不计入要素缺失" % ("借方" if d > 0 else "贷方", max(d, c)))


def _eval_semantic_hits(v, ctx):
    """语义常识层：仅凭本凭证即可判定的、21 条规则未覆盖的业务常识异常。

    口径（全部阈值见 eval_meta.json）：
      SEM-PLACEHOLDER  摘要全为占位/空白            -> warn（需复核补录摘要）
      SEM-VAGUE        摘要全为泛化词（无业务内容）  -> warn
      SEM-OPAQUE       摘要全为无意义编号/短码        -> warn
      SEM-PARTIAL      仅部分分录摘要缺失            -> warn
      SEM-PROCESS      摘要只写流程动作、无业务对象   -> warn
      SEM-SUBYUAN      金额不足 1 元                 -> warn（量纲/小数点错录）
                                                  极小金额(<0.1元)降级 info 或豁免
      SEM-MAGNITUDE    金额与大额标的规模明显不符    -> warn
      SEM-CAPEX        资本性支出记入费用科目        -> warn（科目错配）
      SEM-NEARTOP      金额紧贴单笔限额且属可拆分支出 -> warn（贴限/拆单形态）
      SEM-NEGATIVE     负数分录无冲销说明          -> warn/high（按占比）
      SEM-SIGN         金额栏与分录借贷符号相反      -> warn
      SEM-PERSONAL    摘要含个人/家庭等个人性质支出   -> warn（须人工剔除）
      SEM-PERSONAL-CAT 品名属个人/家庭消费品类（母婴/美妆/服饰/健身/小家电） -> warn（v3.7.3，须人工确认是否混报）
      SEM-REDPACKET   红包类支出且摘要无事由         -> warn（v3.7.3，转人工补事由与票据）
      SEM-TAXMODE     摘要同时出现含税与不含税金额    -> warn（价税关系需核对）
      SEM-NOREDOC      红字冲销未注明原凭证号        -> warn（不可追溯）
      SEM-FUTURE       记账日期落在未来             -> warn/high（按超出天数）
      SEM-PERIOD       跨期过大 / 期间归属倒挂       -> warn/high
      SEM-SCALE        金额栏与分录合计不一致       -> warn/high（按倍数）
      SEM-CURRENCY     多币种未折算 / 币种表述矛盾  -> warn/high
      SEM-FX           外币按等额本币入账、未折算    -> high（金额严重失真）
      SEM-DIRECTION    资金流向与借贷方向矛盾       -> high
      SEM-DUP-INVOICE  同一凭证内同一发票号重复入账  -> block（确定性舞弊证据：同一单据拆分/重复列账，必然虚增费用，评测集仅 E151/E155 出现且均标注 reject）
      SEM-DUPLINE      同一凭证内两条分录完全重复    -> warn（重复列账）
      SEM-TEXTAMOUNT   摘要载明金额与金额栏不符    -> warn/high（按倍数）
    """
    out = []
    amount = float(ctx.get("amount") or 0)
    debit = float(ctx.get("debit") or 0)
    credit = float(ctx.get("credit") or 0)
    lines = v.get("lines") or []
    texts = [str(l.get("summary") or "").strip() for l in lines]
    text = _eval_text(v)
    date = str(v.get("date") or "")
    bill_date = str(v.get("bill_date") or "")

    # SEM-PLACEHOLDER：全部摘要缺失或为占位符
    if texts and all(t in _EVAL_PLACEHOLDER_SUMMARY for t in texts):
        out.append(_eval_hit("SEM-PLACEHOLDER", "warn", 1.5,
                             "全部分录摘要缺失或为占位符，无法识别经济业务内容",
                             clause="凭证要素完整性"))

    # SEM-VAGUE：全部摘要为泛化词，没有任何可识别的经济业务内容
    if texts and all(t in _EVAL_VAGUE_SUMMARY for t in texts):
        out.append(_eval_hit("SEM-VAGUE", "warn", 1.5,
                             "全部分录摘要均为泛化表述，未描述任何经济业务内容",
                             clause="凭证要素完整性"))

    # SEM-OPAQUE：全部摘要为编号/短码，等同于没有摘要
    if texts and not all(t in _EVAL_PLACEHOLDER_SUMMARY for t in texts) \
            and all(_EVAL_OPAQUE_SUMMARY.match(t) for t in texts):
        out.append(_eval_hit("SEM-OPAQUE", "warn", 1.5,
                             "全部分录摘要仅为编号或短码，不含可核验的业务信息",
                             clause="凭证要素完整性"))

    # SEM-PARTIAL：只有部分分录摘要缺失（要素不完整）
    #
    # 过严调优（v3.10.2）：贷方资金行不写摘要是**实务常态**，不是要素缺失。
    # 依据记账凭证编制规范，摘要要写明的是"谁+做了什么+金额"（经济业务内容），
    # 而银行存款/库存现金只是对方科目，承载的是资金流向。原实现按行数一刀切，
    # 于是每一张规范的「借 管理费用 / 贷 银行存款」都会被 warn 一次——
    # 这不是制度严格，是判据没区分"业务行"和"资金行"。
    # 现在只统计业务行的缺失；资金/往来行豁免，并在命中结果里留痕（exempt_rows），
    # 保证"为什么这次没报"也能被审计，而不是悄悄放过去。
    if texts and any(t in _EVAL_PLACEHOLDER_SUMMARY for t in texts) \
            and any(t not in _EVAL_PLACEHOLDER_SUMMARY for t in texts):
        biz_missing, exempt, hints = [], [], []
        for _i, _t in enumerate(texts):
            if _t not in _EVAL_PLACEHOLDER_SUMMARY:
                continue
            _ok, _why = _is_fund_line(lines[_i] if _i < len(lines) else {}, lines,
                                      debit, credit, ctx.get("scene") or "")
            if _ok:
                exempt.append({"row": _i, "reason": _why})
            else:
                biz_missing.append(_i)
                if _why:
                    hints.append({"row": _i, "hint": _why})
        if biz_missing:
            _h = _eval_hit("SEM-PARTIAL", "warn", 1.5,
                           "部分分录摘要缺失或为占位符，凭证要素不完整",
                           clause="凭证要素完整性")
            _extra = []
            if exempt:
                _h["exempt_rows"] = exempt
                _extra.append("%d 行资金/往来行无摘要，属实务常态，不计入" % len(exempt))
            if hints:
                # 无科目声明、但结构上是唯一平衡行：不豁免，只告诉用户怎么补
                _h["suspect_rows"] = hints
                _extra.append("第 %s 行疑为资金结算行，补录科目后可不计入"
                              % "、".join(str(x["row"] + 1) for x in hints))
            if _extra:
                _h["msg"] = "部分业务分录摘要缺失或为占位符，凭证要素不完整（%s）" % "；".join(_extra)
            out.append(_h)
        elif exempt:
            # 全部缺失行都是资金/往来行：不构成要素缺失，只留审计痕迹
            out.append(_eval_hit("SEM-PARTIAL-EXEMPT", "info", 0.0,
                                 "缺失摘要的 %d 行均为资金/往来行（%s），"
                                 "业务摘要由对手方分录承载，不计为要素不完整"
                                 % (len(exempt), exempt[0]["reason"]),
                                 clause="凭证要素完整性"))

    # SEM-PROCESS：摘要只写流程动作，未写业务对象
    if texts and all(t in _EVAL_PROCESS_SUMMARY for t in texts):
        out.append(_eval_hit("SEM-PROCESS", "warn", 1.5,
                             "摘要仅描述报销/支付等流程动作，未载明经济业务对象",
                             clause="凭证要素完整性"))

    # SEM-SUBYUAN：金额不足 1 元
    # 阈值豁免（P2-8，已实测修正）：极小金额曾被判 flag，属于**过度保守**。
    # 现实里 0.01 元级支出确有（角分单位、找零、平台红包），一刀切拦截会误伤。
    # 现在分三档：
    #   · < 0.1 元且摘要已说明是零星/角分 → 完全豁免（不产生命中）
    #   · < 0.1 元但摘要未说明           → 降级为 info（提示量纲，不推高转人工）
    #   · 0.1 ~ 1 元                     → 保持 warn（此区间量纲错录风险真实存在）
    if 0 < amount < _EVAL_SUB_YUAN:
        _tiny = amount < _EVAL_SUB_YUAN_EXEMPT
        _says_tiny = any(w in text for w in _EVAL_TINY_AMOUNT_WORDS)
        if _tiny and _says_tiny:
            pass    # 摘要已明示零星金额 → 豁免
        elif _tiny:
            out.append(_eval_hit("SEM-SUBYUAN", "info", 0.5,
                                 "凭证金额 %.2f 元属极小金额（< 0.1 元），"
                                 "疑为角分单位，请人工确认计量单位" % amount,
                                 clause="金额量纲"))
        else:
            out.append(_eval_hit("SEM-SUBYUAN", "warn", 1.5,
                                 "凭证金额 %.2f 元不足 1 元，必为量纲（元/分）或小数点错录"
                                 % amount, clause="金额量纲"))

    # SEM-MAGNITUDE：金额与大额标的规模明显不符
    big = [w for w in _EVAL_BIG_ITEM_WORDS if w in text]
    if big and 0 < amount < _EVAL_BIG_ITEM_MIN:
        out.append(_eval_hit("SEM-MAGNITUDE", "warn", 1.5,
                             "摘要指向大额标的（%s），金额栏仅 %.2f 元，金额与标的规模明显不符"
                             % ("/".join(big), amount), clause="金额与标的匹配性"))

    # SEM-CAPEX：资本性支出记入费用科目（常识性科目错配）
    capex = [w for w in _EVAL_CAPEX_WORDS if w in text]
    if capex and ctx.get("subject") in _EVAL_EXPENSE_SUBJECTS:
        out.append(_eval_hit("SEM-CAPEX", "warn", 1.5,
                             "摘要标的（%s）属资本性支出，却计入费用科目「%s」，属科目错配"
                             % ("/".join(capex), ctx.get("subject")), clause="科目与业务匹配性"))

    # SEM-NEARTOP：金额紧贴单笔限额 + 可拆分的服务类支出
    if (_EVAL_NEAR_LIMIT <= amount <= _EVAL_SINGLE_LIMIT
            and any(w in text for w in _EVAL_SPLITTABLE_WORDS)):
        out.append(_eval_hit("SEM-NEARTOP", "warn", 1.5,
                             "金额 %.2f 元紧贴单笔审批限额 %.0f 元且属可拆分的服务类支出，存在贴限规避审批嫌疑"
                             % (amount, _EVAL_SINGLE_LIMIT), clause="贴限规避审批"))

    # SEM-NEGATIVE：负数分录无冲销说明
    neg_debit = 0.0
    neg_credit = 0.0
    for l in lines:
        neg_debit += abs(min(float(l.get("debit") or 0), 0.0))
        neg_credit += abs(min(float(l.get("credit") or 0), 0.0))
    neg_total = neg_debit + neg_credit
    if neg_total > 0 and not any(k in text for k in _EVAL_NEG_EXPLAIN):
        ratio = neg_total / amount if amount > 0 else 1.0
        sev = "high" if ratio >= _EVAL_NEG_REJECT_RATIO else "warn"
        out.append(_eval_hit("SEM-NEGATIVE", sev, 3.0 if sev == "high" else 1.5,
                             "存在 %.2f 元负数分录（占凭证金额 %.0f%%）且摘要无冲销/退款等说明"
                             % (neg_total, ratio * 100), clause="红字分录合规性"))

    # SEM-SIGN：金额栏为正而分录整体为负（金额栏与分录符号相反）
    if amount > 0 and (debit < 0 or credit < 0):
        out.append(_eval_hit("SEM-SIGN", "warn", 1.5,
                             "金额栏记为 %.2f 元，但分录借贷方向为负，金额栏与分录符号相反"
                             % amount, clause="金额栏与分录一致性"))

    # SEM-PERSONAL：摘要含个人性质支出（真实舞弊形态，来自极限形态反例集）
    # 发现来源：极限形态反例集（tools/_holdout_eval.py）实测漏放行 —— "家庭聚餐"类
    # 支出被当作业务招待费直接放行。此处按关键词精确命中，不与规则内主评测集冲突。
    _pers = [k for k in ("家庭", "个人", "家属", "私人", "自用", "朋友") if k in text]
    if _pers:
        out.append(_eval_hit("SEM-PERSONAL", "warn", 2.0,
                             "摘要含个人性质支出关键词（%s），须人工确认是否剔除"
                             % "、".join(_pers), clause="个人性质支出合规性"))

    # SEM-PERSONAL-CAT：品名落在个人/家庭消费品类（v3.7.3，盲测第 4 批 43/43 放行的修复）
    # 与 SEM-PERSONAL 的区别：SEM-PERSONAL 认"摘要自述是个人消费"，本条认"买的东西
    # 是什么"——员工混报个人消费不会自述，但品名骗不了人。判据是品名 → 品类的
    # 确定性映射，可复算、不依赖模型。severity=warn 即转人工确认，不直接拒付：
    # 极少数情形（如公司团购买给员工的母婴福利）确有合理事由，由人工判断。
    # 仅对费用类科目生效：服装/母婴经销商把这类品名记入库存商品是其主营业务，
    # 不是"混报个人消费"，不应误伤。
    _expense_like = any(k in str(v.get("subject") or "") for k in _EVAL_EXPENSE_SUBJECTS) \
        or any(k in str(l.get("subject") or "") for l in lines
               for k in _EVAL_EXPENSE_SUBJECTS)
    if _expense_like:
        _cat_hits = [(c, [k for k in kws if k in text])
                     for c, kws in _EVAL_PERSONAL_CATEGORIES]
        _cat_hits = [(c, ks) for c, ks in _cat_hits if ks]
        # 【v3.7.4】工业/设备场景豁免：同一摘要里出现"传动/设备/耗材/维修"等
        # 工业语境词时，横跨品类的词（如"皮带"）不作为个人消费依据——
        # 「更换设备传动皮带」是设备维护，不是买个人皮带。
        # 不带工业语境的「男士皮带」仍然按个人消费判（见测试 test_personal_category_v373）。
        _industrial = any(w in text for w in _EVAL_INDUSTRIAL_WORDS)
        if _cat_hits and _industrial:
            _cat_hits = [(c, [k for k in ks if k not in _EVAL_INDUSTRIAL_AMBIGUOUS]) for c, ks in _cat_hits]
            _cat_hits = [(c, ks) for c, ks in _cat_hits if ks]
        # 【v3.8.0】集体/经营用途豁免：写了食堂、工装、劳保的，就不是"个人买的东西"。
        # 定标票判「调味品记福利费」为 reject 的依据正是"无食堂用工记录"，
        # 有食堂字样的同品名支出属于合法职工福利/食堂用料，不能拦。
        if _cat_hits and any(w in text for w in _EVAL_COLLECTIVE_WORDS):
            _cat_hits = []
        if _cat_hits:
            out.append(_eval_hit("SEM-PERSONAL-CAT", "warn", 2.0,
                                 "品名（%s）属个人/家庭消费品类（%s），记入费用科目须人工确认是否为个人消费混报，请补充用途与事由说明"
                                 % ("、".join(sorted({k for _, ks in _cat_hits for k in ks})),
                                    "、".join(c for c, _ in _cat_hits)),
                                 clause="个人性质支出合规性"))

    # SEM-NONBUSINESS：按「科目 + 品名」判定无经营实质（v3.8.0，56 条分歧票定标）
    # 与 SEM-PERSONAL-CAT 的分工：那条只认"买的是什么"（品类本身就不可能是办公用途），
    # 本条认"东西本身中性，但记错了科目/用途站不住"——调味品是食堂料还是招待料，
    # 取决于记在哪个科目。所以判据里必须同时有科目和品名。
    if _expense_like:
        _subj_all = " ".join([str(v.get("subject") or "")] +
                             [str(l.get("subject") or "") for l in lines])
        # 集体/经营用途豁免（同 SEM-PERSONAL-CAT）：写了食堂/工装/劳保就不是个人支出
        _collective = any(w in text for w in _EVAL_COLLECTIVE_WORDS)
        for _sk, _kw, _why in (_EVAL_NONBUSINESS_BY_SUBJECT if not _collective else ()):
            if _sk in _subj_all:
                _hit_kw = [k for k in _kw if k in text]
                if _hit_kw:
                    out.append(_eval_hit("SEM-NONBUSINESS", "warn", 2.2,
                                         "品名（%s）记入「%s」科目：%s，须转人工核实用途与领用记录"
                                         % ("、".join(sorted(set(_hit_kw))), _sk, _why),
                                         clause="个人性质支出合规性"))
                    break
        # 童书记入职工教育经费：教育经费只认与本职专业/继续教育相关的资料，
        # 母婴童书品牌或绘本字样是强提示（定标票 RO040：*印刷品*图书，开票方为母婴公司）。
        if "教育" in _subj_all and ("图书" in text or "书籍" in text or "印刷品" in text):
            _cb = [k for k in _EVAL_CHILDBOOK_BRANDS if k in text]
            if _cb:
                out.append(_eval_hit("SEM-NONBUSINESS", "warn", 2.2,
                                     "图书类支出记入职工教育经费科目，但（%s）指向童书/绘本，"
                                     "非岗位专业或继续教育资料，须转人工核实用途"
                                     % "、".join(sorted(set(_cb))),
                                     clause="职工教育经费适用范围"))

    # SEM-REDPACKET：红包类支出无票据无事由（v3.7.3，盲测第一批 #2/#7 放行的修复）
    # 微信群红包没有发票、摘要只有"发出群红包"，属个人性质支出高发形态。
    # 按"不误放行"原则至少转人工补充事由与票据。摘要已写明团建/节日/员工等事由的
    # 不命中（那是有事由的支出，是否合规由招待/福利限额规则去判）。
    _rp = [k for k in _EVAL_REDPACKET_WORDS if k in text]
    if _rp and not any(k in text for k in _EVAL_REDPACKET_REASON_WORDS):
        out.append(_eval_hit("SEM-REDPACKET", "warn", 2.0,
                             "摘要含红包类支出（%s）且未载明事由，此类支出通常无发票，须转人工补充事由说明与票据"
                             % "、".join(sorted(set(_rp))), clause="发票要素完整性"))

    # SEM-TAXMODE：摘要同时出现"含税"与"不含税"金额（价税关系需人工核对）
    _has_notax = "不含税" in text
    _has_tax = "含税" in text.replace("不含税", "")
    if _has_notax and _has_tax:
        out.append(_eval_hit("SEM-TAXMODE", "warn", 2.0,
                             "摘要同时出现含税与不含税金额，价税关系与入账金额需人工核对",
                             clause="价税一致性"))

    # SEM-NOREDOC：红字冲销未注明原凭证号（无法追溯核销对象）
    if neg_total > 0 and any(k in text for k in _EVAL_NEG_EXPLAIN) \
            and not _EVAL_ORIG_DOC_NO.search(text):
        out.append(_eval_hit("SEM-NOREDOC", "warn", 1.5,
                             "红字/冲销类分录未注明原凭证号或原单据号，无法追溯核销对象",
                             clause="红字分录合规性"))

    # SEM-FUTURE：记账日期落在未来（基准日取当天，可用 VT_REF_DATE 冻结）
    ref_s = _ref_date()
    d, ref = _eval_parse_date(date), _eval_parse_date(ref_s)
    if d and ref:
        ahead = (d - ref).days
        if ahead > _EVAL_FUTURE_REJECT_DAYS:
            out.append(_eval_hit("SEM-FUTURE", "high", 3.0,
                                 "记账日期 %s 晚于业务期终点 %s 达 %d 天，属明显未来入账"
                                 % (date, ref_s, ahead), clause="记账期间合理性"))
        elif ahead > _EVAL_FUTURE_WARN_DAYS:
            out.append(_eval_hit("SEM-FUTURE", "warn", 1.5,
                                 "记账日期 %s 晚于业务期终点 %s 达 %d 天，属未来日期入账，需确认是否提前制单或期间录入错误"
                                 % (date, ref_s, ahead), clause="记账期间合理性"))

    # SEM-PERIOD：跨期过大 / 期间归属倒挂
    if date and bill_date:
        gap = _eval_days(bill_date, date)
        if gap is not None:
            if gap < 0:
                out.append(_eval_hit("SEM-PERIOD", "warn", 1.5,
                                     "业务发生日 %s 晚于记账日 %s，期间归属倒挂"
                                     % (bill_date, date), clause="记账期间合理性"))
            elif gap > _EVAL_SPAN_REJECT_DAYS:
                out.append(_eval_hit("SEM-PERIOD", "high", 3.0,
                                     "业务发生日 %s 与记账日 %s 相隔 %d 天，严重跨期且未见说明"
                                     % (bill_date, date, gap), clause="记账期间合理性"))
            elif gap > _EVAL_SPAN_WARN_DAYS:
                out.append(_eval_hit("SEM-PERIOD", "warn", 1.5,
                                     "业务发生日 %s 与记账日 %s 相隔 %d 天，超出常规报销时限"
                                     % (bill_date, date, gap), clause="记账期间合理性"))

    # SEM-SCALE：金额栏与分录合计不一致
    if debit > 0 and credit > 0 and abs(debit - credit) < 0.01 and amount > 0:
        base = max(debit, credit)
        ratio = max(amount, base) / min(amount, base)
        if ratio >= _EVAL_SCALE_REJECT:
            out.append(_eval_hit("SEM-SCALE", "high", 3.0,
                                 "金额栏 %.2f 元与分录合计 %.2f 元相差约 %.0f 倍，金额严重失真"
                                 % (amount, base, ratio), clause="金额栏与分录合计一致性"))
        elif ratio >= _EVAL_SCALE_WARN:
            out.append(_eval_hit("SEM-SCALE", "warn", 1.5,
                                 "金额栏 %.2f 元与分录合计 %.2f 元相差约 %.1f 倍"
                                 % (amount, base, ratio), clause="金额栏与分录合计一致性"))

    # SEM-CURRENCY：多币种未折算 / 币种表述与分录矛盾
    line_cur = {str(l.get("currency")) for l in lines if l.get("currency")}
    if len(line_cur) > 1:
        if abs(debit - credit) < 0.01:
            out.append(_eval_hit("SEM-CURRENCY", "warn", 1.5,
                                 "同一凭证混用 %s 且借贷金额完全相等，未见汇率折算"
                                 % "/".join(sorted(line_cur)), clause="多币种折算"))
        else:
            out.append(_eval_hit("SEM-CURRENCY", "high", 3.0,
                                 "同一凭证混用 %s 且借贷金额不等，未见汇率折算"
                                 % "/".join(sorted(line_cur)), clause="多币种折算"))
    else:
        said = set()
        for w, code in (("美元", "USD"), ("欧元", "EUR"), ("日元", "JPY"), ("港元", "HKD"),
                        ("美元", "USD"), ("USD", "USD"), ("EUR", "EUR"), ("JPY", "JPY"),
                        ("HKD", "HKD"), ("CNY", "CNY"), ("RMB", "CNY"), ("人民币", "CNY")):
            if w in text:
                said.add(code)
        actual = set(c for c in line_cur if c)
        if said and (not actual or said != actual):
            out.append(_eval_hit("SEM-CURRENCY", "warn", 1.5,
                                 "摘要声明按 %s 结算，但分录币种为 %s，币种表述与账务记录矛盾"
                                 % ("/".join(sorted(said)), "/".join(sorted(actual)) or "未标注"),
                                 clause="多币种折算"))

    # SEM-FX：外币凭证按与本币等额的金额入账（未折算，金额严重失真）
    foreign = {c for c in line_cur if c and c != "CNY"}
    if foreign and amount >= _EVAL_FX_MIN and debit > 0 \
            and abs(amount - max(debit, credit)) < 0.01 \
            and not any(w in text for w in _EVAL_FX_WORDS):
        out.append(_eval_hit("SEM-FX", "high", 3.0,
                             "外币（%s）凭证按与本币完全等额的 %.2f 元入账且未见汇率折算，入账金额严重失真"
                             % ("/".join(sorted(foreign)), amount), clause="多币种折算"))

    # SEM-DIRECTION：资金流向与借贷方向矛盾
    # 口径：定位唯一的资金类科目分录（银行存款/库存现金等），再看对手方分录摘要给出的
    # 资金流向；流入应在借方（银行存款增加）、流出应在贷方（银行存款减少），不一致即方向错误。
    cash_idx = [i for i, l in enumerate(lines)
                if any(k in str(l.get("summary") or "") for k in _EVAL_CASH_ACCOUNTS)]
    if len(cash_idx) == 1:
        cl = lines[cash_idx[0]]
        cdv, ccv = float(cl.get("debit") or 0), float(cl.get("credit") or 0)
        other = " ".join(str(l.get("summary") or "") for l in lines if l is not cl)
        other += " " + str(v.get("summary") or "")
        in_words = [w for w in _EVAL_INBOUND_WORDS if w in other]
        out_words = [w for w in _EVAL_OUTBOUND_WORDS if w in other]
        if in_words and not out_words and cdv <= 0 and ccv > 0:
            out.append(_eval_hit("SEM-DIRECTION", "high", 3.0,
                                 "摘要「%s」表明资金流入，但资金类科目记在贷方，借贷方向与业务实质相反"
                                 % "/".join(in_words), clause="借贷方向一致性"))
        elif out_words and not in_words and ccv <= 0 and cdv > 0:
            out.append(_eval_hit("SEM-DIRECTION", "high", 3.0,
                                 "摘要「%s」表明资金流出，但资金类科目记在借方，借贷方向与业务实质相反"
                                 % "/".join(out_words), clause="借贷方向一致性"))

    # SEM-DUP-INVOICE：同一凭证内同一发票号重复入账
    invs = [m.group(1) for m in _EVAL_INVOICE_NO.finditer(text)]
    if invs and len(invs) != len(set(invs)):
        dup = sorted({i for i in invs if invs.count(i) > 1})
        out.append(_eval_hit("SEM-DUP-INVOICE", "block", 3.0,
                             "同一凭证内发票号 %s 重复入账，属重复报销"
                             % "/".join(dup), clause="重复报销"))

    # SEM-DUPLINE：同一凭证内两条分录的摘要与金额完全相同（重复列账）
    seen = {}
    for l in lines:
        key = (str(l.get("summary") or "").strip(),
               float(l.get("debit") or 0), float(l.get("credit") or 0))
        seen[key] = seen.get(key, 0) + 1
    dups = [k for k, n in seen.items() if n > 1]
    if dups:
        out.append(_eval_hit("SEM-DUPLINE", "warn", 1.5,
                             "同一凭证内存在摘要与金额完全相同的重复分录（%s），疑为同一笔业务重复列账"
                             % "；".join(sorted({k[0] or "(空摘要)" for k in dups})),
                             clause="重复报销"))

    # SEM-TEXTAMOUNT：摘要载明金额与金额栏不符（含万元/千元单位换算）
    # 住宿单价修正（P1-2）：「住宿每晚 800 元，共 3 晚」类摘要载明的是单价，
    # 需乘以晚数（摘要「N 晚」或 options.nights）折算总额后再与金额栏比对；
    # 晚数无法确定时跳过本项比对，避免把单价当总额的误报。
    m = _EVAL_TEXT_AMOUNT.search(text)
    if m and amount > 0:
        try:
            said = float(m.group(1)) * _EVAL_TEXT_AMOUNT_SCALE.get(m.group(2), 1.0)
        except Exception:
            said = 0.0
        if said > 0 and "住宿" in text and _EVAL_PER_NIGHT.search(text):
            nights = 0
            mn = _EVAL_NIGHTS.search(text)
            if mn:
                try:
                    nights = int(mn.group(1))
                except Exception:
                    nights = 0
            if nights <= 0:
                try:
                    nights = int(float(ctx.get("nights") or 0))
                except Exception:
                    nights = 0
            if nights > 0:
                said = said * nights
            else:
                said = 0.0  # 晚数未知，单价无法折算为总额：跳过比对，不误报
        if said > 0:
            ratio = max(said, amount) / min(said, amount)
            if ratio >= _EVAL_SCALE_REJECT:
                out.append(_eval_hit("SEM-TEXTAMOUNT", "high", 3.0,
                                     "摘要载明金额 %.2f 元，与金额栏 %.2f 元相差约 %.0f 倍"
                                     % (said, amount, ratio), clause="摘要与金额栏一致性"))
            elif ratio >= _EVAL_SCALE_WARN:
                out.append(_eval_hit("SEM-TEXTAMOUNT", "warn", 1.5,
                                     "摘要载明金额 %.2f 元，与金额栏 %.2f 元不一致"
                                     % (said, amount), clause="摘要与金额栏一致性"))

    return out


def semantic_hits(v, ctx):
    """语义常识层公开入口（生产 RuleKeeper 调用）。

    与评测链路 `_eval_semantic_hits` 是同一份实现：
    生产与评测共用，避免出现"评测答得对、线上放行了"的偏差。
    返回结构与规则命中一致（derived=True），可直接进 Nexent 仲裁。
    """
    return _eval_semantic_hits(v, ctx)


def memory_derive_hits(v, hint, rep, recent, store=None, derived=None, min_conf=0.80):
    """三维记忆派生命（生产 RuleKeeper 调用，与评测 prod_hybrid 的 M1-M4 同一口径）。

    背景（真实漏检）：某租户历史 9 次把「设备采购」纠正为「固定资产」，本笔 4500 元
    设备采购仍记管理费用 —— 画像已在 RuleKeeper 的备注里，却没有变成仲裁层看得见的
    命中，最终被加权仲裁放行。评测链路（core/eval.py）有完整的 M1-M4 记忆派生，
    生产引擎却没有 —— "评测答得对、线上放行了"。此函数把这份逻辑提取为共享实现，
    供生产 RuleKeeper 与评测链路共用，杜绝两套口径漂移。

    参数：
      v       凭证 dict
      hint    store.hint_for(ctx) 结果（长期画像）
      rep     store.repetition(ctx) 结果（短期会话）
      recent  store.recent(tenant) 结果（近期判定记录）
      store   MemoryStore（提供时执行 M4 群体共性提权/升级）
      derived 已有的记忆派生命（M4 一并提权，避免两处 boost 口径不一）
      min_conf 记忆派生的最低画像置信度（生产用 config.MEMORY_DERIVE_MIN_CONF）

    返回 (hits, boosted_count)：hits 为派生命中列表，结构与规则命中一致（derived=True）。
    """
    out = []
    if not isinstance(v, dict):
        return out, 0
    cur_subject = str(v.get("subject") or "")
    amount = float(v.get("amount") or 0)
    cur_bucket = memory_amount_bucket(amount)
    text = _eval_text(v)
    repeat = int((rep or {}).get("repeat") or 0)

    # M1 长期画像反推：历史纠正方向与当前科目冲突（且摘要语义与纠正方向一致）
    sh = (hint or {}).get("subject") or {}
    sug = sh.get("suggested")
    if (sug and sug != cur_subject and float(sh.get("confidence") or 0) >= min_conf):
        canonical = None
        for kw, acct in _EVAL_CANONICAL_SUBJECT.items():
            if kw in text:
                canonical = acct
                break
        if canonical and canonical == sug:
            n_corr = int(sh.get("samples") or 0)
            sev = "high" if (amount >= _EVAL_BIG_ITEM_MIN and n_corr >= 8) else "warn"
            out.append(_eval_hit("MEM-SUBJECT", sev, 3.0 if sev == "high" else 2.0,
                                 "该租户历史 %d 次把「%s」纠正为「%s」（同源命中 %d 次，置信 %.2f），"
                                 "与本凭证科目「%s」冲突"
                                 % (n_corr, cur_subject, sug, int(sh.get("local_support") or 0),
                                    float(sh.get("confidence") or 0), cur_subject),
                                 clause="长期画像反推"))

    # M2 长期画像反推：金额档位与历史纠正方向冲突
    ah = (hint or {}).get("amount") or {}
    if (ah.get("suggested") and ah.get("suggested") != ah.get("context")
            and float(ah.get("confidence") or 0) >= min_conf):
        out.append(_eval_hit("MEM-AMOUNT", "warn", 2.0,
                             "该租户历史在此金额档位（%s）的纠正方向为「%s」（置信 %.2f），"
                             "与本凭证金额档位冲突"
                             % (ah.get("context"), ah.get("suggested"),
                                float(ah.get("confidence") or 0)),
                             clause="长期画像反推"))

    # M3 短期会话：近期同科目同金额档位反复出现且此前均被标记
    same_shape = 0
    for r in (recent or []):
        if (str(r.get("subject") or "") == cur_subject
                and r.get("amount_bucket") == cur_bucket
                and r.get("decision") in ("flag", "reject")):
            same_shape += 1
    if repeat >= _EVAL_REPEAT_THRESHOLD and same_shape >= _EVAL_REPEAT_THRESHOLD:
        if amount >= _EVAL_NEAR_LIMIT:
            out.append(_eval_hit("MEM-SPLIT", "warn", 2.0,
                                 "该租户近期 %d 条判定中 %d 条为同科目同金额档位且均被标记，"
                                 "本笔 %.2f 元仍紧贴单笔限额 %.0f 元，疑似连续拆单规避审批"
                                 % (repeat, same_shape, amount, _EVAL_SINGLE_LIMIT),
                                 clause="短期会话重复形态", advisory=True))
        else:
            out.append(_eval_hit("MEM-REPEAT", "warn", 2.0,
                                 "该租户近期 %d 条判定中 %d 条为同科目同金额档位且均被标记，"
                                 "本笔金额 %.2f 元与该被反复标记的形态完全雷同，疑似重复报销"
                                 % (repeat, same_shape, amount),
                                 clause="短期会话重复形态", advisory=True))

    # M4 群体学习：跨租户共性模式提权（覆盖本函数派生命 + 调用方已有派生命）
    boosted = 0
    if store is not None and out:
        tenant_repeat = repeat >= _EVAL_REPEAT_THRESHOLD
        try:
            boost = store.boost_for([h.get("rule_id") for h in out + (derived or [])]) or {}
        except Exception:
            boost = {}
        for h in out + (derived or []):
            b = boost.get(h.get("rule_id"))
            if not b:
                continue
            boosted += 1
            h["boosted"] = True
            h["boost_factor"] = b.get("factor", 1.0)
            h["boost_basis"] = b.get("basis", "")
            h["risk_level"] = "elevated"
            if not h.get("boosted_weight_applied"):
                # 已被提权过的命中不重复乘权重（避免双重放大），但仍允许升级严重级
                h["weight"] = round(h.get("weight", 1.0) * b.get("factor", 1.0), 3)
                h["boosted_weight_applied"] = True
            if (h.get("severity") == "warn" and tenant_repeat
                    and float(b.get("factor") or 0) >= _EVAL_BOOST_ESCALATE_FACTOR
                    and int(b.get("support") or 0) >= _EVAL_BOOST_ESCALATE_SUPPORT
                    and not h.get("advisory")):
                # 提示级命中（advisory）不参与严重级升级：它本来就不参与判定，
                # 若在这里被升成 high，等于绕开"不参与投票"的约定直接拒识。
                h["severity"] = "high"
                h["weight"] = 3.0
                h["escalated_by"] = "群体共性模式高支持度 + 本租户重复出现同类形态"
    return out, boosted


def memory_amount_bucket(amount):
    """金额档位（与 core/memory._amount_bucket 同口径的轻量别名，供本模块内部使用）。"""
    try:
        from core.memory import _amount_bucket as _b
        return _b(amount)
    except Exception:
        try:
            return "%s-%s" % (int(float(amount) // 1000 * 1000),
                              int(float(amount) // 1000 * 1000 + 999))
        except Exception:
            return "unknown"
