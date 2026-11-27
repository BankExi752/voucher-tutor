"""
core/coa.py —— 会计科目白名单（Chart of Accounts）与合法性校验。

为什么需要
----------
外部复核实测：科目写「火星费用-星际差旅」、金额 300 元，系统返回 accept 0.868。
一个凭证复核系统不校验科目是否存在于账套，等于承认"会计想写什么就写什么"，
那么所有依赖科目语义的规则（差旅标准、招待限额、固定资产判定）都可以被绕过。

科目表从哪来（v3.11 起：配置驱动）
----------------------------------
判定表**不再写死在本文件**，而是来自 data/coa/<profile_id>.json，由
core/coa_profile.py 加载、沿 extends 链合并、校验。理由是可证伪的：

    编码    企业会计准则              小企业会计准则
    4001    实收资本（权益，贷）      生产成本（成本，借）
    5001    生产成本（成本，借）      主营业务收入（损益，贷）
    5301    研发支出（成本，借）      营业外收入（损益，贷）
    6602    管理费用                  不存在（小企业是 5602）

同一串数字在两套准则下方向与性质相反。改造前 _CODE_MAP 硬编码企业准则口径，
`from_code("5001")` 恒返回「生产成本」——小企业账套传 5001（实为主营业务收入）
会被认成成本，**收入记成成本**。所以按编码判断前必须先确定账套适用的准则。

本模块的三类来源（优先级从高到低）：
  1) 当前 profile（data/coa/*.json，默认 cas_general）；
  2) core/subject_map.py 的 PARENT_MAP —— 项目自己维护的父子科目表；
  3) core/subject_tree.py 的 ELEMENT_TABLE / SCENE_TABLE —— 决策树候选科目。
  2/3 是对 profile 的**补充**而非替代：它们含有账套里实际建过的明细
  （如「应付职工薪酬-工资」），profile 里没有就补进来。
  4) profile 加载失败时回退到本文件的 _BUILTIN（改造前的白名单），
     保证配置坏了不至于让整条规则链失效——但会通过 LOAD_ERROR 出声，
     不允许"静默降级"（降级会让"配置没生效"看起来像"配置生效了但没变化"）。

判定口径（宽进严出）
--------------------
* 精确命中 → 合法；
* 是某合法科目的下级（"管理费用-办公费-文具"）→ 取决于该父级的 detail_policy：
  · open   → 允许自由扩展（父级本身没定义过明细，或企业自设明细）；
  · closed → 下级必须是表里已定义的那个（否则"管理费用-火星费"就混过去了）；
* 是某合法科目的父级（"管理费用"）→ 合法，但属于"需细化"，由决策树给建议，
  不在这里报错；
* 其余 → 非法。这才是"火星费用"该被拦住的地方。

两条补充口径（v3.12，见 data/coa/cas_smb.json）
------------------------------------------------
1) 同义词归一（alias_of）：账套用「社会保险费」，业务却常写「社保」；口径用
   「修理费」，业务常写「维修费」。此类**写法差异**不该判非法，否则复核者会
   骂"正常凭证被咬"。归一后仍返回 canonical，让人看见它落到了哪条科目。
   注意：同义词只解决"叫什么"，不解决"能不能自造"——后者靠 detail_policy。
2) 臆造词典（nonsense_terms）：`open` 策略与"父级无已定义明细"这两条放行规则
   本意是"允许企业自设明细"，但实测把「银行存款-月球分行」「应交税费-火星税」
   也放行了。这是"宽进"的必要代价，不能靠收紧白名单解决（真实业务确实需要
   「银行存款-工商银行-基本户」这种自由层级）。所以另设一层**是否可能为真**
   的判定：段级命中臆造词直接判非法，词表是数据不是代码，可按租户调整。

本模块只做判定，不改任何数据。
"""

from __future__ import annotations

import re
import sys
import unicodedata

__all__ = ["is_known", "suggest", "detail", "ALL_SUBJECTS", "normalize",
           "source_of", "from_code", "codes", "render_code", "reload",
           "ACTIVE_PROFILE", "LOAD_ERROR", "PROFILE_INFO"]

# 当前生效的账套（profile 加载失败时为 None，表示退回内置表）
ACTIVE_PROFILE = None
LOAD_ERROR = ""
PROFILE_INFO = {}

# ---------------------------------------------------------------------------
# 内置兜底表（改造前的白名单，仅在 profile 加载失败时使用）
# ---------------------------------------------------------------------------
# 保留它不是为了"继续写死"，而是为了让配置损坏时的行为可预测：
# 宁可退回旧口径（已知正确），也不要在半张表上做判断（未知且难查）。
_BUILTIN = {
    "资产": [
        "库存现金", "银行存款", "其他货币资金", "应收账款", "应收票据",
        "预付账款", "其他应收款", "坏账准备", "材料采购", "在途物资",
        "原材料", "材料成本差异", "库存商品", "发出商品", "商品进销差价",
        "委托加工物资", "周转材料", "低值易耗品", "存货跌价准备",
        "固定资产", "累计折旧", "固定资产减值准备", "在建工程", "工程物资",
        "固定资产清理", "无形资产", "累计摊销", "无形资产减值准备",
        "长期待摊费用", "递延所得税资产", "待处理财产损溢",
    ],
    "负债": [
        "短期借款", "应付票据", "应付账款", "预收账款", "合同负债",
        "应付职工薪酬", "应交税费", "应付利息", "应付股利", "其他应付款",
        "长期借款", "应付债券", "长期应付款", "递延收益", "递延所得税负债",
    ],
    "所有者权益": [
        "实收资本", "资本公积", "盈余公积", "本年利润", "利润分配",
        "库存股", "其他综合收益",
    ],
    "成本": [
        "生产成本", "制造费用", "劳务成本", "研发支出", "工程施工",
    ],
    "损益": [
        "主营业务收入", "其他业务收入", "营业外收入", "投资收益",
        "公允价值变动损益", "资产处置损益", "其他收益",
        "主营业务成本", "其他业务成本", "税金及附加", "销售费用",
        "管理费用", "财务费用", "研发费用", "营业外支出", "所得税费用",
        "以前年度损益调整", "信用减值损失", "资产减值损失",
    ],
    "常用明细": [
        "交通费", "差旅费", "办公费", "业务招待费", "职工福利费",
        "会议费", "培训费", "咨询费", "租赁费", "水电费", "通讯费",
        "折旧费", "摊销费", "车辆使用费", "运输费", "装卸费",
    ],
    "费用明细": [
        "管理费用-办公费", "管理费用-差旅费", "管理费用-业务招待费",
        "管理费用-会议费", "管理费用-培训费", "管理费用-咨询费",
        "管理费用-租赁费", "管理费用-职工福利费", "管理费用-折旧费",
        "管理费用-摊销费", "管理费用-水电费", "管理费用-通讯费",
        "管理费用-车辆使用费", "管理费用-劳动保护费", "管理费用-董事会费",
        "销售费用-广告宣传费", "销售费用-业务招待费", "销售费用-运输费",
        "销售费用-装卸费", "销售费用-展览费", "销售费用-样品费",
        "销售费用-售后服务费", "销售费用-职工薪酬", "销售费用-业务宣传费",
        "财务费用-手续费", "财务费用-利息支出", "财务费用-汇兑损益",
        "研发费用-人员人工", "研发费用-直接投入", "研发费用-折旧费用",
        "研发费用-无形资产摊销", "研发费用-其他相关费用",
        "管理费用-职工教育经费", "管理费用-工会经费", "管理费用-劳动保险费",
        "管理费用-住房公积金", "管理费用-社会保险费", "管理费用-聘请中介机构费",
        "管理费用-诉讼费", "管理费用-排污费", "管理费用-技术转让费",
        "管理费用-研究费用", "管理费用-存货盘亏",
        "销售费用-保险费", "销售费用-包装费", "销售费用-招标费",
        "财务费用-现金折扣", "财务费用-票据贴现息",
    ],
}

_BUILTIN_SET = {s for group in _BUILTIN.values() for s in group}

# 内置编码表：与 _BUILTIN 同为兜底（企业会计准则口径）
_BUILTIN_CODES = {
    "1001": "库存现金", "1002": "银行存款", "1012": "其他货币资金",
    "1121": "应收票据", "1122": "应收账款", "1123": "预付账款",
    "1131": "应收股利", "1132": "应收利息", "1221": "其他应收款",
    "1231": "坏账准备", "1401": "材料采购", "1402": "在途物资",
    "1403": "原材料", "1405": "库存商品", "1408": "委托加工物资",
    "1471": "存货跌价准备", "1601": "固定资产", "1602": "累计折旧",
    "1604": "在建工程", "1605": "工程物资", "1606": "固定资产清理",
    "1701": "无形资产", "1702": "累计摊销", "1801": "长期待摊费用",
    "1811": "递延所得税资产", "1901": "待处理财产损溢",
    "2001": "短期借款", "2201": "应付票据", "2202": "应付账款",
    "2203": "预收账款", "2211": "应付职工薪酬", "2221": "应交税费",
    "2231": "应付利息", "2232": "应付股利", "2241": "其他应付款",
    "2401": "递延收益", "2501": "长期借款", "2502": "应付债券",
    "2701": "长期应付款", "2901": "递延所得税负债",
    "4001": "实收资本", "4002": "资本公积", "4101": "盈余公积",
    "4103": "本年利润", "4104": "利润分配", "4201": "库存股",
    "5001": "生产成本", "5101": "制造费用", "5201": "劳务成本",
    "5301": "研发支出", "5401": "工程施工",
    "6001": "主营业务收入", "6051": "其他业务收入", "6111": "投资收益",
    "6301": "营业外收入", "6401": "主营业务成本", "6402": "其他业务成本",
    "6403": "税金及附加", "6601": "销售费用", "6602": "管理费用",
    "6603": "财务费用", "6711": "营业外支出", "6801": "所得税费用",
    "6901": "以前年度损益调整",
}

# 中文连接符归一：全角破折号/长横线/斜杠统一成半角连字符
_SEP = re.compile(r"\s*[—–－/／>＞]+\s*")


def normalize(subject):
    """科目名归一：全角转半角、去空白、统一层级分隔符。"""
    if subject is None:
        return ""
    s = unicodedata.normalize("NFKC", str(subject)).strip()
    s = _SEP.sub("-", s)
    s = re.sub(r"\s+", "", s)
    # 去掉尾部的"科目"二字（"管理费用科目" 与 "管理费用" 等价）
    if s.endswith("科目") and len(s) > 2:
        s = s[:-2]
    return s


def _text(x):
    return str(x).strip() if x is not None else ""


def _load_external():
    """从项目既有资产里取科目，取不到就跳过（不因单点缺失导致整表失效）。"""
    out = {}
    try:
        from core import subject_map as sm
        for parent, kids in (sm.PARENT_MAP or {}).items():
            out.setdefault(normalize(parent), "subject_map.PARENT_MAP")
            for k in kids:
                out.setdefault(normalize(k), "subject_map.PARENT_MAP")
    except Exception:
        pass
    try:
        from core import subject_tree as st
        for table in (getattr(st, "ELEMENT_TABLE", {}), getattr(st, "SCENE_TABLE", {})):
            for _, cands in (table or {}).items():
                for c in cands:
                    name = c.get("subject") if isinstance(c, dict) else c
                    if name:
                        out.setdefault(normalize(name), "subject_tree 候选")
    except Exception:
        pass
    return out


_EXTERNAL = _load_external()


def _build_from_profile(profile_id):
    """按 profile 建判定表；任一环节失败抛异常，由 reload 决定是否回退。"""
    from core import coa_profile
    p = coa_profile.resolve(profile_id)
    issues = coa_profile.validate(profile_id)
    errors = [i for i in issues if i.get("level") == "error"]
    if errors:
        # 配置有硬伤时不静默使用：先报错，让调用方看到"表是坏的"
        raise ValueError("科目表校验未通过：%s" % errors[:3])

    sources = {}
    for e in p["accounts"]:
        nm = normalize(e.get("name"))
        if not nm:
            continue
        sources[nm] = e.get("source_label") or "科目表 profile"
    for nm, src in _EXTERNAL.items():
        if nm:
            sources.setdefault(nm, src)

    top = {normalize(e.get("name")) for e in p["accounts"]
           if e.get("top_level") and normalize(e.get("name")) in sources}

    policy = {}
    for nm, e in p["by_name"].items():
        policy[normalize(nm)] = e.get("detail_policy") or "open"

    children = {}
    for nm in sources:
        if "-" in nm:
            children.setdefault(nm.rsplit("-", 1)[0], set()).add(nm)

    codes = {}
    for code, e in p["by_code"].items():
        flat = "".join(ch for ch in str(code) if ch.isdigit())
        if len(flat) == 4 and normalize(e.get("name")) in sources:
            codes.setdefault(flat, normalize(e.get("name")))

    # 同义词归一：alias_of 指向的真实科目名。alias 条目本身已进 sources（所以
    # is_known 为真），这里额外记下"它其实等于谁"，供 detail() 如实回报。
    by_code = p.get("by_code") or {}
    by_name = p.get("by_name") or {}
    alias = {}
    for e in p["accounts"]:
        tgt = _text(e.get("alias_of"))
        if not tgt:
            continue
        par = by_code.get(tgt) or by_name.get(tgt)
        cn = normalize((par or {}).get("name"))
        nm = normalize(e.get("name"))
        if nm and cn and nm != cn:
            alias[nm] = cn

    nonsense = [normalize(t) for t in (p.get("nonsense_terms") or []) if _text(t)]
    return sources, top, policy, children, codes, p, alias, nonsense


def _build_from_builtin():
    """回退路径：与改造前完全一致的口径。"""
    sources = {}
    for s in _BUILTIN_SET:
        sources[normalize(s)] = "企业会计准则常用科目"
    for s, src in _EXTERNAL.items():
        if s:
            sources.setdefault(s, src)
    for s in _BUILTIN["费用明细"]:
        sources[normalize(s)] = "账套已建账的费用明细"
    top = {normalize(s) for s in
           _BUILTIN["资产"] + _BUILTIN["负债"] + _BUILTIN["所有者权益"]
           + _BUILTIN["成本"] + _BUILTIN["损益"]}
    policy = {}
    children = {}
    for s in sources:
        if "-" in s:
            children.setdefault(s.rsplit("-", 1)[0], set()).add(s)
    # 内置表的口径：一级科目有已建账明细→必须精确命中；父级本身是明细→放行；
    # 一级科目没有任何明细→放行。等价于 closed / open 的推导规则。
    for parent, kids in children.items():
        policy[parent] = "closed" if "-" not in parent else "open"
    codes = {c: normalize(n) for c, n in _BUILTIN_CODES.items()}
    # 兜底路径**不启用** alias / 臆造词典：回退时行为必须与改造前逐字一致，
    # 否则"配置没生效"会被误看成"新功能不起作用"。
    return sources, top, policy, children, codes, {}, {}, []


def reload(profile_id=None):
    """重新加载判定表（切账套 / profile 文件改动后调用）。

    失败时回退到内置表并把原因写进 LOAD_ERROR——**不静默降级**。
    """
    global ACTIVE_PROFILE, LOAD_ERROR, PROFILE_INFO
    global _SOURCES, ALL_SUBJECTS, _TOP_LEVEL, _POLICY, _CHILDREN, _CODE_MAP
    global _ALIAS, _NONSENSE
    pid = profile_id
    err = ""
    if pid is None:
        try:
            import config
            pid = getattr(config, "COA_PROFILE", None)
        except Exception:
            pid = None
    built = None
    try:
        from core import coa_profile
        pid = pid or coa_profile.current()
        built = _build_from_profile(pid)
        ACTIVE_PROFILE = pid
        PROFILE_INFO = {
            "profile_id": pid,
            "name": built[5].get("name"),
            "standard": built[5].get("standard"),
            "standard_name": built[5].get("standard_name"),
            "industry": built[5].get("industry"),
            "industry_name": built[5].get("industry_name"),
            "source": "profile",
        }
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
        built = _build_from_builtin()
        ACTIVE_PROFILE = None
        PROFILE_INFO = {"profile_id": None, "source": "builtin_fallback"}
        try:
            sys.stderr.write("[coa] 科目表 profile 加载失败，已回退内置表：%s\n" % err)
            sys.stderr.flush()
        except Exception:
            pass
    _SOURCES, _TOP_LEVEL, _POLICY, _CHILDREN, _CODE_MAP = built[0], built[1], built[2], built[3], built[4]
    _ALIAS = built[6] if len(built) > 6 else {}
    _NONSENSE = built[7] if len(built) > 7 else []
    ALL_SUBJECTS = sorted(_SOURCES.keys())
    LOAD_ERROR = err
    # 把 alias/臆造词典的条数一并报出来：只看 coa_size 无法区分"扩展包没加载"和
    # "扩展包加载了但没有 alias"——那正是"函数存在≠事情发生"。
    return {"profile": ACTIVE_PROFILE, "coa_size": len(_SOURCES),
            "alias": len(_ALIAS), "nonsense": len(_NONSENSE), "error": err}


# 全量白名单：科目 → 来源（来源用于答辩时说明"这条白名单凭什么在里面"）
_SOURCES, _TOP_LEVEL, _POLICY, _CHILDREN, _CODE_MAP = {}, set(), {}, {}, {}
# 同义词归一（别名科目名 → canonical 科目名）与臆造词典（段级子串命中即非法）
_ALIAS, _NONSENSE = {}, []
ALL_SUBJECTS = []
reload()


def _nonsense_hit(subject):
    """返回命中的臆造词（无命中返回空串）。段级子串匹配。

    为什么放段级而不是整串：臆造词几乎总出现在**末段**（"银行存款-月球分行"），
    但前缀层也可能被污染（"火星费用-星际差旅"），两处都要看。
    """
    if not _NONSENSE:
        return ""
    for seg in normalize(subject).split("-"):
        if not seg:
            continue
        for t in _NONSENSE:
            if t and t in seg:
                return t
    return ""


def source_of(subject):
    s = normalize(subject)
    return _SOURCES.get(s, "")


def is_known(subject):
    """科目是否在账套白名单内。空科目返回 False（由 R004 单独处理缺失）。

    判定顺序（越往下越宽）：
      0) 段级命中臆造词典（"月球分行"/"火星税"）→ 直接非法。这一层在精确命中
         **之前**，因为词表是"不可能存在"的判据，不该被任何白名单条目覆盖；
      1) 精确命中白名单（含 alias 条目，如"管理费用-社保"）；
      2) 一级科目本身（"管理费用"）；
      3) 多级科目：找到**最近的已知父级**再看能不能扩展——
         · 父级 detail_policy=open → 允许继续加明细；
         · 父级 detail_policy=closed → 下级必须用已定义的那个
           （这条是关键：否则"管理费用-火星费"也能靠"是一级科目的下级"混过去）；
         · 父级下没有任何已定义明细 → 无从比对，放行。
    """
    s = normalize(subject)
    if not s:
        return False
    if _nonsense_hit(s):
        return False
    if s in _SOURCES:
        return True
    segs = s.split("-")
    if len(segs) == 1:
        return s in _TOP_LEVEL
    for i in range(len(segs) - 1, 0, -1):
        parent = "-".join(segs[:i])
        if parent not in _SOURCES:
            continue
        if _POLICY.get(parent) == "open":
            return True
        kids = _CHILDREN.get(parent) or set()
        if not kids:
            return True
        return "-".join(segs[:i + 1]) in _SOURCES
    return False


def suggest(subject, limit=3):
    """给出最接近的合法科目，让"科目不存在"这条提示可直接照做。

    排序依据（依次）：
      1) 末级明细名完全一致——"管理费用-广告宣传费"应优先指向
         "销售费用-广告宣传费"，而不是同样以"管理费用"开头的无关明细；
      2) 共同前缀长度；
      3) 编辑距离相似度。
    """
    s = normalize(subject)
    if not s:
        return []
    import difflib
    tail = s.rsplit("-", 1)[-1]
    scored = []
    for cand in _SOURCES:
        n = 0
        for a, b in zip(s, cand):
            if a != b:
                break
            n += 1
        # 【v3.11.8】末级名三档匹配：2=完全一致，1=str 互相包含（"保险费"⊂"社会保险费"），
        # 0=无关。旧版只有完全一致一档，于是"管理费用-保险费"会建议到"交际应酬费"
        # ——那比不给建议更糟：用户照着改会改错科目。包含档只对 >=3 字的末级生效，
        # 避免"其他""费用"这类两字泛词把候选池搅乱。
        ctail = cand.rsplit("-", 1)[-1]
        if cand.endswith("-" + tail):
            tmatch = 2
        elif len(tail) >= 3 and len(ctail) >= 3 and (tail in ctail or ctail in tail):
            tmatch = 1
        else:
            tmatch = 0
        ratio = difflib.SequenceMatcher(None, s, cand).ratio()
        scored.append((tmatch, n, ratio, cand))
    scored.sort(key=lambda x: (-x[0], -x[1], -x[2]))
    out = []
    for tmatch, n, ratio, cand in scored[:limit]:
        if tmatch or n >= 1 or ratio >= 0.5:
            out.append(cand)
    return out


def detail(subject):
    """一次性返回判定详情，供规则命中结果与审计留证使用。

    已知科目也会回报 canonical/aliased：同义词归一后，复核者要能看见
    "我写的『管理费用-社保』被认成了『管理费用-社会保险费』"，
    否则"归一"就是一次静默改写。
    """
    s = normalize(subject)
    known = is_known(s)
    canonical = _ALIAS.get(s, "")
    nh = _nonsense_hit(s)
    # 【v3.11.8】via_policy：known=True 但白名单里没有这一条 —— 它是由多级
    # 「父级 detail_policy=open / 父级无已定义明细」的**宽松策略**放行的。
    # 旧版这个信息只藏在 source="" 里（known=True + source="" 本身就是判据 D
    # 的「一个字段两种含义」），规则层看不见，于是「账套没有这个明细」被
    # 静默当成了「没问题」（probe_holdout H2 实测：12 个词表外臆造词有 4 个
    # 就这样放行，界面上毫无痕迹）。
    return {
        "subject": s,
        "known": known,
        # 白名单精确命中（含 alias 条目本身）才算 verified；策略放行是「无从比对」，
        # 不等于「核对过了」。
        "verified": bool(known and s in _SOURCES),
        "via_policy": bool(known and s not in _SOURCES),
        "source": source_of(s) if known else "",
        "canonical": canonical if known else "",
        "aliased": bool(known and canonical),
        "nonsense_hit": nh,
        "suggestions": [] if known else suggest(s),
        "coa_size": len(_SOURCES),
        "coa_profile": ACTIVE_PROFILE,
    }


def from_code(code):
    """按科目编码反查科目名称；查不到返回空串。

    支持 "6602"、"6602.01"、"660201" 三种写法（取前四位）。
    返回的是**一级科目名**，不含明细——明细要靠摘要/决策树补，
    这里只负责把"科目缺失"这个假阳性消掉。

    注意：同名编码在不同准则下是不同科目（小企业准则 5001 是主营业务收入，
    企业准则 5001 是生产成本），所以这里按**当前账套**反查，不能全局硬编码。
    """
    if code is None:
        return ""
    s = str(code).strip()
    if not s:
        return ""
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) < 4:
        return ""
    name = _CODE_MAP.get(digits[:4], "")
    return normalize(name) if name else ""


def codes():
    """当前账套的「四位一级编码 → 一级科目名」映射（只读副本）。"""
    return dict(_CODE_MAP)


def render_code(code, style=None):
    """按账套的 code_style 渲染科目编码（导出用友/金蝶/浪潮时用）。"""
    try:
        from core import coa_profile
        return coa_profile.render_code(code, style)
    except Exception:
        return str(code or "")
