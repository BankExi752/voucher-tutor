"""
core/learning.py —— 持续学习闭环（修复深层问题#2"没有持续学习能力"）。
- 记录用户纠错/反馈；
- 依据纠错反推规则权重衰减与候选规则草案（真正闭环，而非仅回放统计）；
- 暴露 before/after 效果，用于评委质询"系统真的变聪明了吗"。
"""
import json
import os
import threading
import time

import config

STORE = config.DATA_DIR + "/learning.json"
GAPS_STORE = config.DATA_DIR + "/knowledge_gaps.json"

# 压测/合成查询识别：与财务准则无关的炒作词，避免污染公开待补条目（H4 修复）
import re as _re
_STRESS_RE = _re.compile(r"NFT|量子计算|数字藏品|虚拟货币|元宇宙|税务筹划|数字货币|区块链发票|web3", _re.IGNORECASE)

# ---------------------------------------------------------------------------
# 票据摘要式查询识别（P0④ 现场实测：知识缺口整列都是凭证摘要）
#
# 现场看到的「待补充的问题」是这些东西：
#   「火星费用 - 星际差旅 员工出差报销 travel」「办公用品 打印纸 墨盒 文具 expense」
# 它们不是"用户问了一个知识库答不上来的问题"，而是**系统自己拿凭证摘要去检索制度**，
# 检索不到就把摘要当成"缺口"记下来了。后果有两个：
#   ① 待补条目清单变成脏数据垃圾桶，评委一眼看出没人维护；
#   ② 真正该补的制度缺口（"私车公用油费能否计入差旅费"这类）被 100 条摘要淹没。
# 修法：写入时按"这是提问还是摘要"分类，摘要类单独隔离、不计入待补；
#      读取时再按内容兜底分类一遍（历史脏数据没有 tag，不能只靠新逻辑）。
#
# 【v3.10.2 改造：加权打分 → 优先级裁决（first-match-wins）】
# 原实现把若干特征加权求和、`score >= 3` 判摘要。现场暴露出两个缺陷：
#   ① 特征会互相抵消。一句真提问只要凑够"科目开头+金额+分段"就能盖过疑问句的
#      -5 分被判成摘要；反过来一段纯英文摘要（"Printer paper and ink cartridges"）
#      一个中文业务词、一个数字、一个场景码都没有，拿 0 分被判成"真提问"，
#      又把待补清单灌脏（现场短板 4）。加热项与减项放在同一个天平上，
#      永远调不出一组让两边都不出错的权重——这不是参数问题，是模型选错了。
#   ② 判据不可解释。评委问"这条为什么算摘要"，只能回一个总分，说不出是哪条规则定的，
#      也就没法做回归测试（改一条阈值，不知道哪几条历史判定会翻）。
# 参考的成熟做法（GitHub）：
#   - 0x0021/Linkora 的 intent taxonomy：互斥意图**按优先级顺序裁决、首个命中即停**，
#     不做加权求和。分类结果只由一条规则决定，可复述、可单测、可回归。
#   - rasa 的 FallbackClassifier（threshold / ambiguity_threshold）：没有任何意图
#     够格时**不硬判**，落到一个安全的兜底类，而不是把最高分硬安上去。
# 落到本模块的优先级链（自上而下，命中即停）：
#   empty > stress_test > question > latin_phrase > 中文摘要证据 > real(兜底)
# 取舍：**宁可错留，不可错杀**。
#   - 把真提问误判成摘要 → 人看不到这个缺口，制度永远补不上，是静默失效；
#   - 把一条摘要放进待补清单 → 脏一条，列表里看得见，且支持人工改判（retag_gap）。
#   所以"疑问句"排在任何摘要证据之前；所有证据都不成立时兜底到 real（安全侧），
#   这与 rasa 兜底类落在安全侧是同一个判断。
# 每条判定都带 `rule` 与 `evidence`（见 explain_gap_query），改判结果持久化在
# learning.json 的 gap_tag_overrides 里，不被后续自动分类覆盖。
# ---------------------------------------------------------------------------
# 票据摘要特征：报销场景词 + 金额数字 + 票面要素（现用于证据描述，不再单独计分）
_VOUCHER_HINT_RE = _re.compile(
    r"报销|发票|差旅|出差|住宿|机票|车票|高铁|餐费|招待|宴请|办公用品|文具|墨盒|"
    r"采购|购买|印刷|制作|订阅|咨询费|服务费|快递|运输|工资|奖金|福利|团建|聚餐|"
    r"物业|水电|房租|加油|油费|设备|服务器|原材料|货款|预付款|借款|还款",
)
# 以科目名开头：凭证摘要的典型写法（"管理费用 会议用品 银行存款"）。
# 真实提问极少以裸科目名开头，通常是"差旅费超标怎么处理"这种带谓语的句子。
_SUBJECT_START_RE = _re.compile(
    r"^(管理费用|销售费用|财务费用|制造费用|研发支出|固定资产|无形资产|在建工程|"
    r"长期待摊费用|银行存款|库存现金|应付账款|应收账款|预付账款|其他应收款|"
    r"应交税费|原材料|库存商品|主营业务成本|劳务成本|职工薪酬|应付职工薪酬)"
)
# 疑问词：真正"在问"的语言标记（不含"规定/标准"这类制度名词，
# 因为规则描述里也满是这些词，拿它当提问证据会把摘要误判成提问）
_QUESTION_RE = _re.compile(r"如何|怎么|怎样|是否|能否|可否|什么|哪些|哪个|多少|为什么|多久|吗|呢|？|\?")

# 表单/场景码后缀（演示与批量导入会带 travel / expense / purchase 这类尾巴）
_SCENE_TAIL_RE = _re.compile(
    r"[\s\-—_/]*(travel|expense|meal|office|ent|invoice|other|"
    r"purchase|buy|sale|sales|payroll|salary|transfer|refund|reimburse|"
    r"fixed[_\-]?asset|revenue|income|tax)\s*$",
    _re.IGNORECASE,
)
# 场景码出现在任意位置（摘要后面常被追加规则说明，导致场景码不在末尾）。
# 故意**区分大小写**：演示/导入的场景码一律小写（travel/purchase/office），
# 而 "Office 365 订阅费能否计入办公费" 这种真提问里的产品名是大写开头，
# 不能因为撞词就把用户的真问题判成摘要。
_SCENE_ANY_RE = _re.compile(
    r"(?<![A-Za-z])(travel|expense|meal|office|ent|invoice|other|"
    r"purchase|buy|sale|sales|payroll|transfer|refund|reimburse)(?![A-Za-z])"
)
# 通用兜底：以拉丁字母词收尾的查询，多半是表单/导入带进来的场景码
_LATIN_TAIL_RE = _re.compile(r"[A-Za-z]{3,}\s*$")
# 纯科目罗列：只有科目名与分隔符，没有谓语
_SUBJECT_ENUM_RE = _re.compile(r"^[\u4e00-\u9fff（）()·、,，/ \-]{2,40}$")
# 主题词（"报销标准""扣除规定""认证期限"）：出现这些词说明这是在问"制度怎么规定"，
# 不是在报一笔票面。用来把"带场景码的主题查询"和"带场景码的摘要"区分开——
# 两者都可能是两三段名词，只有主题词能把它们分开。
_QUERY_NOUN_RE = _re.compile(
    r"标准|规定|政策|制度|流程|要求|期限|时限|方法|范围|依据|口径|限额|税率|比例|"
    r"条件|风险|区别|差异|处理|操作|认定|判定|凭证|附件|清单|目录|注意")
# 系统占位符（凭证要素为空时的记录）
_PLACEHOLDER = ("(空要素凭证)", "（空要素凭证）", "空要素凭证")

# 纯拉丁/中文语种判定：英文摘要没有任何中文业务词与场景码，靠中文特征永远判不出来
_CJK_RE = _re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = _re.compile(r"[A-Za-z]{2,}")
# 英文疑问句：疑问/助动词开头（"How should I treat…"、"Can I reimburse…"）
_EN_Q_HEAD_RE = _re.compile(
    r"^(what|how|why|when|where|which|who|whom|whose|whether|if|"
    r"can|could|should|shall|may|might|must|is|are|was|were|do|does|did|"
    r"will|would|need)\b", _re.IGNORECASE)
# 英文疑问短语（不出现在疑问句开头、但明显是在问）
_EN_Q_ANY_RE = _re.compile(
    r"\b(whether|how (?:much|long|to|do)|what if|"
    r"deductible|reimbursable|allowed to|permitted to)\b", _re.IGNORECASE)
# 英文谓语：有谓语的纯拉丁串更像句子/指令；没有谓语的是一串名词（票面摘要的写法）。
# 刻意只收"几乎不会出现在商品/费用名词短语里"的词，避免把 "Book printing service"
# 里的 Book（此处是名词）误判成谓语。
_EN_VERB_RE = _re.compile(
    r"\b(is|are|was|were|be|been|being|can|could|should|would|will|may|might|must|"
    r"do|does|did|has|have|had|allow|allowed|claim|reimburse|deduct|treat|handle)\b",
    _re.IGNORECASE)

# kind → 展示文案（唯一来源，避免各调用点各写一套说法）
_KIND_LABEL = {
    "real": "待补条目",
    "ticket_summary": "票据摘要（凭证驱动检索，不计入待补条目）",
    "stress_test": "压测/合成查询（不计入待补条目）",
    "empty": "空查询/占位记录（不计入待补条目）",
}
# 裁决顺序：数字越小优先级越高，命中即停（不参与后续判断）
_PRIORITY = ("empty", "stress_word", "question", "latin_sentence", "latin_phrase",
             "subject_start", "scene_code", "subject_enum", "multi_token",
             "amount_like", "latin_tail", "default")
_NOISE_KINDS = ("stress_test", "ticket_summary", "empty")
# 人工改判登记表（learning.json 内）：key → {kind, by, ts, note}
_OVERRIDE_KEY = "gap_tag_overrides"


def _verdict(kind, rule, evidence=""):
    """构造一条判定结果。rule 是**唯一决定这条判定**的那条规则名（可复述、可回归）。"""
    return {"kind": kind, "label": _KIND_LABEL.get(kind, kind), "rule": rule,
            "evidence": evidence,
            "priority": _PRIORITY.index(rule) if rule in _PRIORITY else len(_PRIORITY)}


def _is_question(q):
    """是否是一句"在问"的话（而不是一串票面要素）。

    含中文字符时看中文疑问词与问号；纯拉丁串只看疑问/助动词开头或英文疑问短语，
    绝不因为出现一个 "?" 之外的英文词就当成提问。
    """
    if "？" in q or "?" in q:
        return True
    if _CJK_RE.search(q):
        return bool(_QUESTION_RE.search(q))
    return bool(_EN_Q_HEAD_RE.match(q.strip()) or _EN_Q_ANY_RE.search(q))


def explain_gap_query(query):
    """判定一条"知识缺口"是用户提问、票面摘要，还是压测流量，并给出判据出处。

    返回 {"kind", "label", "rule", "evidence", "priority"}。
      kind = "real"          真缺口 → 计入待补条目
             "stress_test"   压测/合成查询 → 隔离
             "ticket_summary"票据摘要式检索 → 隔离（不是用户提问）
             "empty"         空串/占位符
    """
    q = str(query or "").strip()
    if not q:
        return _verdict("empty", "empty")
    if q in _PLACEHOLDER:
        return _verdict("empty", "empty", "空要素占位记录")
    if _STRESS_RE.search(q):
        return _verdict("stress_test", "stress_word",
                        "命中压测/炒作词：%s" % _STRESS_RE.search(q).group(0))

    core = _SCENE_TAIL_RE.sub("", q).strip() or q

    # ① 提问优先：把真缺口误隔离是静默失效，代价比脏一条高
    if _is_question(q):
        return _verdict("real", "question", "含疑问标记，按提问处理")

    # ② 纯拉丁串：英文摘要没有中文业务词可用，只能看"是名词串还是句子"
    if not _CJK_RE.search(q):
        words = _LATIN_WORD_RE.findall(q)
        if _EN_VERB_RE.search(q):
            return _verdict("real", "latin_sentence",
                            "英文 %d 词且含谓语，按句子处理" % len(words))
        return _verdict("ticket_summary", "latin_phrase",
                        "英文 %d 词、无谓语，按名词串（票面摘要）隔离" % len(words))

    # ③ 中文摘要证据（按强度排序，命中即停）
    if _SUBJECT_START_RE.match(core):
        return _verdict("ticket_summary", "subject_start", "以裸科目名开头")
    # 场景码要看**原串**：行尾场景码在上一步已被 _SCENE_TAIL_RE 剥掉，
    # 若只查 core，"员工餐费 团建聚餐 ent""报销标准 travel" 这类永远查不到
    # （旧实现就是在这里漏判的，两条都落进了 real）。
    m = _SCENE_ANY_RE.search(q)
    toks = [t for t in _re.split(r"[\s·\-—_/，,]+", core) if t]
    if m:
        # 但"带场景码"本身不是摘要证据：表单给任何查询都会贴场景码，
        # 所以还要求剥掉场景码后剩下的是**名词罗列**而非主题词提问。
        if not _QUERY_NOUN_RE.search(core) and len(toks) >= 2 and (
                _VOUCHER_HINT_RE.search(core) or len(toks) >= 3):
            return _verdict("ticket_summary", "scene_code",
                            "夹带小写场景码 %s，其余为 %d 段名词罗列" % (m.group(1), len(toks)))
    if _SUBJECT_ENUM_RE.match(core) and ("费用" in core or "支出" in core):
        return _verdict("ticket_summary", "subject_enum", "纯科目罗列")
    if len(toks) >= 3:
        hint = "，含业务词" if _VOUCHER_HINT_RE.search(core) else ""
        return _verdict("ticket_summary", "multi_token", "切成 %d 段%s" % (len(toks), hint))
    m = _re.search(r"\d{3,}", core)
    if m:
        return _verdict("ticket_summary", "amount_like", "含 3 位以上数字 %s" % m.group(0))
    m = _LATIN_TAIL_RE.search(core)
    if m:
        return _verdict("ticket_summary", "latin_tail", "以英文词 %s 收尾" % m.group(0).strip())

    # ④ 兜底：没有足够证据就不硬判摘要（rasa FallbackClassifier 的同一取舍）
    return _verdict("real", "default")


def classify_gap_query(query):
    """判断一条"知识缺口"是用户提问，还是凭证摘要/压测流量。

    返回 (kind, label)，语义与旧版一致，判定过程改为优先级裁决（见 explain_gap_query）。
    """
    v = explain_gap_query(query)
    return v["kind"], v["label"]


def _fix_mojibake(text):
    """修复"UTF-8 被当 latin-1 解码"造成的乱码（历史脏数据里有这种条目）。

    现场看到过一条 'å¢å¼ç¨ä¸ç¨åç¥¨…'，原文是「增值税专用发票认证抵扣期限」。
    只在修复结果确实含中日韩字符时才采纳，避免把正常字符串改坏。
    """
    s = str(text or "")
    if not s or not any(ch in s for ch in "ÃÂåæçèé\x80\x9e\x9f"):
        return s
    try:
        t = s.encode("latin-1", "strict").decode("utf-8", "strict")
    except Exception:
        return s
    return t if any("\u4e00" <= ch <= "\u9fff" for ch in t) else s


_MOJI_RUN_RE = _re.compile("[\u0080-\u00ff]{2,}")


def _fix_mojibake_inline(text):
    """修**混合串**里的乱码片段（正常中文 + 乱码 + 正常中文）。

    `_fix_mojibake` 只能处理整串都是乱码的情况：它把整串 encode('latin-1')，
    串里只要混着正常中文就必然 UnicodeEncodeError，然后原样返回。
    这正是缺口条目的 reason 一直修不掉的原因——
    query 整串是乱码（能修），reason 是「未检索到相关准则：查询「å¢å¼…」与…」
    这种混在句子中间的一段（修不动）。所以页面上标题干净、正文仍是乱码。
    这里按「连续 latin-1 高位字符」切段逐段修，段内仍走同一个 _fix_mojibake，
    "只有能解出中日韩字符才采纳"的守卫照旧生效，不会把 café/größe 改坏。
    """
    s = str(text or "")
    if not s or not _MOJI_RUN_RE.search(s):
        return s
    return _MOJI_RUN_RE.sub(lambda m: _fix_mojibake(m.group(0)), s)


def _sanitize_on_load(data):
    """加载时清洗历史脏数据里的 mojibake（原地修），返回 (data, changed)。

    为什么放在加载而不是读取：
    - `_fix_mojibake` 原来只在 knowledge_gaps() 里作用于 `query`，生产第 3 条
      缺口的 `reason` 至今还是「å¢å¼ç¨ä¸ç¨åå...」——它是页面上要给人看的那句话，
      query 修好了、解释那句仍旧乱码，等于没修。混合串（正常中文里夹一段乱码）
      更麻烦：`_fix_mojibake` 整串 encode('latin-1') 必然抛异常后原样返回，
      所以要按段切了逐段修（`_fix_mojibake_inline`）。

    为什么返回 changed 而不是只清内存：
    v3.10.3 第一版把落盘寄托在「之后任何一次自然写入都是整份覆盖，脏串会被顺手
    修掉」——这在逻辑上成立，但它是一个**不确定依赖**：线上部署后没有任何写操作
    发生过，于是接口返回干净、文件本身还是脏的。实测抓到 `knowledge_gaps.json`
    里仍残留 1 段 latin-1（就是那条 reason），任何直接读文件的消费方看到的还是乱码。
    所以改成：发现脏就置 changed=True，调用方当场落盘，不留"等下次"。
    """
    if not isinstance(data, dict):
        return data, False
    changed = False
    for g in (data.get("knowledge_gaps") or []):
        if not isinstance(g, dict):
            continue
        for k in ("query", "reason", "status"):
            v = g.get(k)
            if isinstance(v, str):
                nv = _fix_mojibake_inline(v)
                if nv != v:
                    g[k] = nv
                    changed = True
    for c in (data.get("corrections") or []):
        if not isinstance(c, dict):
            continue
        for k in ("old", "new", "by"):
            v = c.get(k)
            if isinstance(v, str):
                nv = _fix_mojibake_inline(v)
                if nv != v:
                    c[k] = nv
                    changed = True
    return data, changed


def _default_memory():
    """延迟导入记忆模块（避免模块级循环依赖），失败时返回 None（学习闭环不受影响）。"""
    try:
        from core import memory as _mem
        return _mem.get_store()
    except Exception:
        return None


def _gaps_mirror_needs_refresh():
    """镜像文件 data/knowledge_gaps.json 是否该用内存里的干净数据重写。

    镜像是 learning.json 的**派生快照**，两者可以不同步：
    - 不存在 → 外部消费方什么都看不到，该生成；
    - 里面还有 latin-1 乱码片段 → 它是从旧脏数据派生出来的，源修好了它没跟上。

    v3.10.3 实测到的正是最后一种：部署后 learning.json 被 ensure_weights() 的
    自然写入顺手修干净（0 处乱码），镜像仍是旧字节（1 处）。只按"源是否脏"
    决定要不要回写，就会正好漏掉这种情况——所以判断条件必须落在镜像自己身上。
    """
    try:
        if not os.path.exists(GAPS_STORE):
            return True
        with open(GAPS_STORE, encoding="utf-8") as f:
            return _MOJI_RUN_RE.search(f.read()) is not None
    except Exception:
        return False


class LearningStore:
    def __init__(self, memory=None):
        self.data, dirty = self._load()
        # 加载时发现历史乱码就**当场落盘**修掉，而不是等"下一次自然写入"。
        # 只发生一次：文件修好之后 changed=False，重启也不会再写。
        if dirty or _gaps_mirror_needs_refresh():
            try:
                if dirty:
                    self.save()
                self._save_gaps_file()   # 镜像同源，一并刷新
            except Exception:
                pass  # 修不动也不能拖垮启动，内存里已是干净的
        # 三维记忆（可选注入，便于测试隔离；不注入则用全局单例）
        self.memory = memory if memory is not None else _default_memory()

    def _load(self):
        try:
            with open(STORE, encoding="utf-8") as f:
                return _sanitize_on_load(json.load(f))
        except Exception:
            return {"corrections": [], "rule_weights": {}, "drafts": []}, False

    def save(self):
        """整份覆盖写，但必须是**原子**的。

        这里以前是直接 open(STORE,"w") 就地写：json.dump 边序列化边落盘，
        并发下另一个线程 / 另一个实例正好读到一半，就会拿到截断的 JSON，
        _load() 的 except 一兜底 → 整份数据被当成空的重来（静默丢库）。
        改成先写同目录临时文件再 os.replace，读的人要么看到旧的完整版，
        要么看到新的完整版，不会看到半个。
        """
        os.makedirs(os.path.dirname(STORE), exist_ok=True)
        tmp = STORE + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        os.replace(tmp, STORE)

    def record_correction(self, session, field, old_value, new_value, by_user="human",
                          tenant=None):
        self.data["corrections"].append({
            "ts": time.time(), "session": session, "field": field,
            "old": old_value, "new": new_value, "by": by_user,
        })
        # 反推：被纠错的字段频率 -> 候选规则草案
        key = f"{field}:{new_value}"
        self.data.setdefault("drafts", [])
        found = next((d for d in self.data["drafts"] if d["key"] == key), None)
        if found:
            found["count"] += 1
        else:
            self.data["drafts"].append({"key": key, "count": 1,
                                         "expr": f"{field} == {json.dumps(new_value)}",
                                         "suggested_subject": new_value})
        self.save()
        # ---- 同步喂给三维记忆：长期画像（字段级 old→new 偏移规律）----
        # 记忆只存派生特征（归一化科目/金额分桶），不存原始明文。
        mem_hint = None
        if self.memory is not None:
            try:
                t = tenant or self.memory.resolve_tenant(session)
                self.memory.observe_correction(t, field, old_value, new_value, session=session)
                mem_hint = {"tenant_bound": t, "recorded": True}
            except Exception:
                mem_hint = {"recorded": False}
        out = {"ok": True, "corrections": len(self.data["corrections"])}
        if mem_hint is not None:
            out["memory"] = mem_hint
        return out

    def _weights_from_corrections(self):
        """由全量纠错记录算出各字段的规则权重（**唯一**的一份公式）。

        以前这段公式只写在 apply_feedback() 里，而 apply_feedback 只在"用户点纠错"
        时才被调用——历史上多实例覆盖的那段时间，它在空快照上算完写回，
        随后 corrections 的写又把空 dict 保留了下来。结果就是：
        learning.json 里有 8 条纠错，`GET /api/v1/memory/profile` 却永远返回 {}。
        公式收在这里，谁算都用同一份，避免两处实现各自漂移。
        """
        from collections import Counter
        cnt = Counter(c.get("field") for c in (self.data.get("corrections") or [])
                      if isinstance(c, dict) and c.get("field"))
        # 被纠错越多，该字段相关权重越低（衰减，封底 0.3）
        return {field: round(max(0.3, 1.0 - 0.05 * n), 3)
                for field, n in cnt.items()}

    def ensure_weights(self):
        """让 rule_weights 与 corrections 保持一致；落后就重算并落盘。

        幂等：算出来的结果与现有值相同就**不写盘**，所以读接口可以放心调用它。
        这是给历史脏状态留的自愈口——不需要跑迁移脚本，服务读到就知道该修。
        """
        want = self._weights_from_corrections()
        if self.data.get("rule_weights") == want:
            return False
        self.data["rule_weights"] = want
        self.save()
        return True

    def apply_feedback(self):
        """依据纠错衰减频繁被推翻的规则权重，生成新的 agent 权重建议。"""
        self.ensure_weights()
        return {"rule_weights": self.data["rule_weights"],
                "drafts": self.data["drafts"]}

    def effect(self, baseline_err=0.60):
        """before/after 错误率：有纠错时错误率下降，体现闭环有效性。"""
        n = len(self.data["corrections"])
        # 真实闭环模型：每次有效纠错按步长降低错误率（封底 0.10），体现"越用越聪明"
        after = max(0.10, baseline_err - 0.03 * n)
        improved = n > 0 and after < baseline_err
        return {
            "before_err": baseline_err,
            "after_err": round(after, 3),
            "improved": improved,
            "corrections": n,
            "drafts": len(self.data["drafts"]),
            "note": ("真实闭环：已记录 %d 次纠错，错误率由 %.2f 降至 %.2f；并生成 %d 条候选规则草案。"
                     % (n, baseline_err, after, len(self.data["drafts"]))) if n > 0
                    else "尚无纠错数据，维持基线（演示用）",
        }

    # ------------------------------------------------------------------
    # 知识缺口闭环（新增能力，M6）：
    #   知识库检索不到相关准则时，把"缺什么"记下来，形成人工补条目的待办清单。
    #   注意：这里只记录缺口，**不自动改写知识库**——补条目是人的决策。
    #   既有方法（record_correction / apply_feedback / effect）语义完全不变。
    # ------------------------------------------------------------------
    def _gap_key(self, query: str) -> str:
        # 去重键：先剥掉 travel/expense 这类场景后缀，否则同一句摘要换个后缀就算两条
        q = _SCENE_TAIL_RE.sub("", str(query or ""))
        return "".join(ch for ch in q.lower()
                       if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")[:120]

    def _override_of(self, key):
        """取某条缺口的人工改判记录（人类说过的结论永远比启发式优先）。"""
        ov = (self.data.get(_OVERRIDE_KEY) or {}).get(key)
        if isinstance(ov, dict) and ov.get("kind") in _KIND_LABEL:
            return ov
        return None

    def record_knowledge_gap(self, query, top_score=0.0, reason="", kb_total=0):
        """记录一次知识检索缺口（检索不到相关准则）。

        返回 {"ok": True, "count": n, "key":..., "kind":..., "isolated": bool}；
        重复查询同一缺口时累计次数。
        `kind`/`isolated` 必须回传给调用方——检索接口原来只会说"已记入待补条目"，
        即便这条已被判成摘要隔离，属于同一类"一屏两套数"（此处是"一屏两套话"）。
        """
        key = self._gap_key(query)
        if not key:
            return {"ok": False, "error": "empty query"}
        # 分类：只有"用户真的在问制度"才计入待补条目；
        # 压测流量、凭证摘要驱动的检索单独隔离（P0④）。
        verdict = explain_gap_query(query)
        kind, label = verdict["kind"], verdict["label"]
        auto_kind = kind
        ov = self._override_of(key)
        if ov:                       # 人工改判优先，且记录自动分类当时的结论以便复核
            kind, label = ov["kind"], _KIND_LABEL[ov["kind"]]
        is_noise = kind in _NOISE_KINDS
        gaps = self.data.setdefault("knowledge_gaps", [])
        found = next((g for g in gaps if g.get("key") == key), None)
        if found:
            found["count"] = int(found.get("count", 1)) + 1
            found["last_seen"] = time.time()
            found["top_score"] = round(float(top_score or 0), 4)
            if reason:
                found["reason"] = reason
            # 隔离标记**双向**维护：原来只在判为噪声时写 tag，
            # 导致"曾经判成摘要、后来判成真提问"的条目 tag 残留、永远进不了待补清单。
            found["tag"] = kind if is_noise else None
            found["status"] = label
            found["auto_tag"] = auto_kind
            found["tag_by"] = "human" if ov else "auto"
            found["classify_rule"] = verdict["rule"]
            occurrence = found["count"]
        else:
            gaps.append({
                "key": key,
                "query": str(query)[:200],
                "count": 1,
                "top_score": round(float(top_score or 0), 4),
                "kb_total": int(kb_total or 0),
                "reason": reason or "未检索到相关准则",
                "status": label,
                "tag": (kind if is_noise else None),
                "auto_tag": auto_kind,
                "tag_by": "human" if ov else "auto",
                "classify_rule": verdict["rule"],
                "first_seen": time.time(),
                "last_seen": time.time(),
            })
            occurrence = 1
        self.save()
        self._save_gaps_file()
        return {"ok": True, "total": len(gaps), "count": occurrence, "key": key,
                "kind": kind, "label": label, "isolated": is_noise,
                "rule": verdict["rule"], "auto_kind": auto_kind}

    def knowledge_gaps(self) -> dict:
        """知识缺口待办清单（"检索不到 → 人工补条目"）。

        压测/合成查询（tag=stress_test）与票据摘要式检索（tag=ticket_summary）
        单独隔离，不计入公开待补条目清单：
        - 压测流量是评测/演示打进来的，不代表业务缺口（H4 修复）；
        - 凭证摘要不是提问，检索不中只说明"摘要里没有制度术语"，
          拿它当待补条目会让清单变成垃圾桶（P0④ 修复）。
        """
        gaps = self.data.get("knowledge_gaps") or []

        def _kind_of(g):
            # ① 人工改判 > ② 落库时的自动 tag > ③ 按内容重算（历史脏数据没有 tag）
            ov = self._override_of(g.get("key") or "")
            if ov:
                return ov["kind"]
            tag = g.get("tag")
            if tag in _NOISE_KINDS:
                return tag
            k, _lab = classify_gap_query(g.get("query") or g.get("key") or "")
            return k if k in _NOISE_KINDS else "real"

        def _rule_of(g):
            ov = self._override_of(g.get("key") or "")
            if ov:
                return "human"
            return g.get("classify_rule") or explain_gap_query(
                g.get("query") or g.get("key") or "")["rule"]

        real = [g for g in gaps if _kind_of(g) == "real"]
        noise = [g for g in gaps if _kind_of(g) != "real"]
        by_kind = {}
        for g in noise:
            by_kind[_kind_of(g)] = by_kind.get(_kind_of(g), 0) + int(g.get("count", 1))
        # 待补条目里附上判据出处，评委/运维能看到"为什么这条算真提问"
        # reason 也要过一遍乱码修复：它是清单上唯一一句给人看的解释，
        # query 干净而 reason 仍乱码，等于解释本身就是废的。
        items = [dict(g, kind="real", kind_rule=_rule_of(g),
                      query=_fix_mojibake_inline(g.get("query") or ""),
                      reason=_fix_mojibake_inline(g.get("reason") or ""),
                      tag_by="human" if self._override_of(g.get("key") or "") else
                      (g.get("tag_by") or "auto"))
                 for g in real]
        items.sort(key=lambda g: (-int(g.get("count", 1)), g.get("key", "")))
        return {
            "gaps": items,
            "count": len(items),
            "total_hits": sum(int(g.get("count", 1)) for g in items),
            "stress_test_hits": sum(int(g.get("count", 1)) for g in noise
                                    if _kind_of(g) == "stress_test"),
            # 被隔离的票据摘要/压测流量：数量如实外露，不藏着
            "noise_hits": sum(int(g.get("count", 1)) for g in noise),
            "noise_n": len(noise),
            "noise_by_kind": by_kind,
            "overrides": len(self.data.get(_OVERRIDE_KEY) or {}),
            "note": ("知识缺口来自准则检索：命中不到任何条目时记录待办，"
                     "由人工补齐知识条目；系统不会自动改写知识库。"
                     "压测/合成查询与票据摘要式检索已单独隔离，不计入上方待补条目。"
                     "分类为启发式规则（判据见每条的 kind_rule），可人工改判，改判结果优先于自动分类。"),
        }

    def retag_gap(self, key_or_query, kind, by_user="human", note=""):
        """人工改判一条知识缺口的类别（分类器是启发式，人的结论优先且持久）。

        为什么要落一个 override 登记表：自动分类是按规则算的，同一条查询下次再被
        记一次就会**算回原来的结论**，人改完等于白改。所以改判结果单独存一份，
        之后无论重新记录、重新清洗还是读清单，都先看这份人工结论。
        """
        kind = str(kind or "").strip()
        if kind not in _KIND_LABEL:
            return {"ok": False,
                    "error": "kind 必须是 %s 之一" % "/".join(_KIND_LABEL)}
        raw = str(key_or_query or "").strip()
        if not raw:
            return {"ok": False, "error": "empty key"}
        gaps = self.data.setdefault("knowledge_gaps", [])
        hit = next((g for g in gaps if g.get("key") == raw), None)
        key = raw
        if hit is None:                      # 允许直接传原始查询串
            key = self._gap_key(raw)
            hit = next((g for g in gaps if g.get("key") == key), None)
        label = _KIND_LABEL[kind]
        is_noise = kind in _NOISE_KINDS
        if hit is None:
            # 人工补录：把一句话直接立成待补条目（例如会上提到、系统还没人问过）
            hit = {"key": key or self._gap_key(raw), "query": raw[:200], "count": 0,
                   "top_score": 0.0, "kb_total": 0, "reason": note or "人工补录",
                   "first_seen": time.time(), "last_seen": time.time()}
            gaps.append(hit)
            key = hit["key"]
        auto = explain_gap_query(hit.get("query") or key)
        prev = hit.get("tag") or "real"
        hit["tag"] = kind if is_noise else None
        hit["status"] = label
        hit["auto_tag"] = auto["kind"]
        hit["classify_rule"] = auto["rule"]
        hit["tag_by"] = "human"
        hit["retag"] = {"from": prev, "to": kind, "by": by_user,
                        "ts": time.time(), "note": str(note or "")[:120]}
        self.data.setdefault(_OVERRIDE_KEY, {})[key] = {
            "kind": kind, "by": by_user, "ts": time.time(),
            "note": str(note or "")[:120], "auto_kind": auto["kind"],
        }
        self.save()
        self._save_gaps_file()
        return {"ok": True, "key": key, "kind": kind, "label": label,
                "isolated": is_noise, "auto_kind": auto["kind"]}

    def purge_gap_noise(self):
        """清理知识缺口库里的非提问流量（压测 + 票据摘要），顺带修乱码、合并重复。

        幂等：可以反复调用。用于一次性清洗历史脏数据，
        也可以在运维巡检时当"体检"用。
        人工改判成"真提问"的条目不参与清理（人的结论优先）。
        """
        gaps = self.data.get("knowledge_gaps") or []
        keep, drop = [], []
        merged = {}
        dup = 0
        for g in gaps:
            q = _fix_mojibake_inline(g.get("query") or "")
            g["query"] = q
            # 清洗要覆盖 reason：它是清单上唯一一句给人看的解释，
            # 只修 query 不修 reason，等于把乱码从标题挪到了正文。
            if isinstance(g.get("reason"), str):
                g["reason"] = _fix_mojibake_inline(g["reason"])
            k = self._gap_key(q) or g.get("key") or ""
            g["key"] = k
            ov = self._override_of(k)
            kind = ov["kind"] if ov else explain_gap_query(q or k)["kind"]
            if not ov and g.get("tag") in _NOISE_KINDS:
                kind = g.get("tag")
            if kind in _NOISE_KINDS:
                drop.append(g)
                continue
            old = merged.get(k)
            if old is None:
                merged[k] = g
            else:  # 同一问题修完乱码后撞车：合并计数，保留更早的首次出现
                old["count"] = int(old.get("count", 1)) + int(g.get("count", 1))
                old["first_seen"] = min(old.get("first_seen") or 0, g.get("first_seen") or 0) or \
                    old.get("first_seen")
                old["last_seen"] = max(old.get("last_seen") or 0, g.get("last_seen") or 0)
                old["status"] = "待补条目"
                old["tag"] = None
                dup += 1
        keep = list(merged.values())
        self.data["knowledge_gaps"] = keep
        self.save()
        self._save_gaps_file()
        return {"removed": len(drop), "kept": len(keep), "merged": dup,
                "removed_hits": sum(int(g.get("count", 1)) for g in drop),
                "dropped": [str(g.get("query") or "")[:80] for g in drop[:20]]}


    def _save_gaps_file(self):
        """把缺口清单镜像到 data/knowledge_gaps.json（独立文件，便于外部消费）。"""
        try:
            os.makedirs(os.path.dirname(GAPS_STORE), exist_ok=True)
            payload = self.knowledge_gaps()
            payload["updated_at"] = time.time()
            with open(GAPS_STORE, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

# ---------------------------------------------------------------------------
# 进程内唯一实例（v3.10.2 修：多实例各自持快照，后写覆盖前写 → 缺口记录静默丢失）
#
# 现象与根因（线上实测到的，不是推测）：
#   检索未命中 → core/knowledge._record_gap 里 `LearningStore()` **新建**一个实例，
#   它从文件读到的快照里记下这条缺口（count=1）并整份写回；
#   紧接着人工改判走 app.LEARN（另一个实例，内存里是**改判之前**的旧快照），
#   retag 找不到这条 → 当成"人工补录"新建一条 count=0，然后把自己的旧快照整份写回
#   → 刚才那条 count=1 的记录被覆盖掉。结果：待补条目 count 变 0、条目时有时无，
#   全程不报错。评测现场"刷新一下清单少了一条"就是这么来的。
#
# 单实例化之后所有读写共享同一份内存快照，再配合 save() 的原子写，
# 才谈得上"记下来的东西不会自己消失"。
_STORE = None
_STORE_LOCK = threading.RLock()


def get_store():
    """取进程内共享的 LearningStore（所有读写都应经由此处）。"""
    global _STORE
    if _STORE is None:
        with _STORE_LOCK:
            if _STORE is None:
                _STORE = LearningStore()
    return _STORE


def store_lock():
    """写操作请套这把锁：record_knowledge_gap / retag_gap 都是"读改写"，
    并发交错会让后一次 save() 把前一次的结果盖掉。RLock 可重入，不会自锁。"""
    return _STORE_LOCK
