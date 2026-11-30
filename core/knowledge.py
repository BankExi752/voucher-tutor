"""
core/knowledge.py —— 准则知识库与 RAG 召回（M6）。

定位
----
系统要回答"为什么错 / 依据哪条准则 / 怎么改"时，必须能检索出**最相关的准则条目**，
而不是返回一份固定列表。本模块提供：

1. 混合打分检索（纯标准库，不依赖 sklearn/tfidf 等第三方包）：
   - 中文按**字符二元组（bigram）**切分，拉丁字母/数字串按整词切分；
   - 字符二元组命中用 **IDF 加权**（在语料上现算），避免"发票"这类高频词把
     不相关条目也拉高——这是"区块链发票 NFT"能被正确判定为知识缺口的关键；
   - 关键词命中（entry.keywords 出现在查询里）单列一路加权，
     保证"差旅费超标"这类精确术语能精确命中对应条目；
   - 标题命中单列一路加权，让"哪一条准则"更贴近用户问法。
   三路加权求和后归一化到 0~1。

2. 显式示弱（knowledge_gap）：
   最高分低于阈值时，**不返回任何条目**，而是返回
   {"hit": False, "knowledge_gap": True, "reason": "..."}，
   明确告诉调用方"未检索到相关准则"，而不是硬凑一条不相关的准则。

3. knowledge_gap 闭环：
   缺口会写入学习数据（core/learning.py 的 record_knowledge_gap，
   落盘到 data/knowledge_gaps.json），形成"检索不到 → 人工补条目"的待办清单。
   **本模块绝不自动改写知识库**——补条目是人的决策。

对外接口
--------
- search(query, top_k=3)               -> [{id, clause_id, title, score, content, source}]
- search_report(query, top_k=3)        -> {"hit", "knowledge_gap", "reason", "results", ...}
- retrieve_for_voucher(voucher, rule_hits, top_k=3) -> 同上结构（Top-3 相关准则）
"""
import json
import math
import os
import re
import time

import config

KNOWLEDGE_PATH = config.DATA_DIR + "/knowledge.json"
GAPS_PATH = config.DATA_DIR + "/knowledge_gaps.json"

# 准则来源声明：本知识库为教学演示用模拟制度，非华为正式文件（回应"准则来源可溯"质询）
KB_DISCLAIMER = ("本知识库为教学模拟制度演示数据，非华为或其他企业的正式文件；"
                 "其中职级限额、审批层级与流程均为演示设计，请以参赛队伍所在企业的实际财务制度为准。")

# 命中阈值：低于此分判定为"未检索到相关准则"（显式示弱）。
#
# 【口径修正 2026-11-05】原值 0.22 太低，外部复核实测抓到"关键词擦边"型误命中：
#   问「差旅费进项税」-> Top-1 0.2674，命中《差旅随附单据》——
#   但 query 里"进项税"三个字**完全没被覆盖**，命中分数全靠"差旅费"一个词撑着，
#   属于答非所问，而且没标 knowledge_gap。
# 新值 0.35 的标定依据（本知识库 73 条语料实测）：
#   真实业务问句 Top-1：0.4560 / 0.4532 / 0.8730 / 0.7471（住宿标准、随附单据、
#     出差审批权限、发票丢失），擦边问句 0.2674，无关问句 0.0000。
#   取 0.35 可挡住擦边命中而不误伤真实问句；对 0.30~0.35 之间的真实问句
#   （如"员工餐费的报销标准"），走既有闭环补一条知识库条目，而不是把阈值压回去。
MIN_SCORE = 0.35

# 三路权重（相加为 1）
W_BIGRAM = 0.34      # 字符二元组 IDF 加权覆盖率
W_KEYWORD = 0.20     # 关键词命中
W_TITLE = 0.14       # 标题命中
W_TITLE_KW = 0.10    # 关键词出现在标题中的强信号（区分同主题的泛条目与专条目）
W_CATEGORY = 0.10    # 业务类别命中（"房租"→"房屋租金"这类同义归类）
W_ENTITY = 0.12      # 业务实体命中（见 ENTITY_TOPICS）

# 业务实体主题：查询命中某主题的任一说法时，条目里出现同主题的任一说法即算主题一致。
# 为什么需要这一层：语料只有 73 条，IDF 会把"差旅""住宿"这类高频领域词压得很低，
# 于是"差旅费超标怎么办"会被"培训费超预算"（共享"费超/超标"二元组）挤到第一，
# 而真正该给的《一线城市住宿标准》《差旅随附单据》反而缺席。
ENTITY_TOPICS = (
    ("差旅", ("差旅", "出差", "住宿", "房费", "酒店", "行程", "伙食补助",
              "机票", "舱位", "公务舱", "经济舱", "进城交通")),
    ("招待", ("招待", "宴请", "接待", "餐费", "礼品", "陪同", "酒水")),
    ("发票", ("发票", "票据", "红字", "税号", "抬头", "电子发票", "水单")),
    ("办公", ("办公用品", "低值易耗品", "耗材", "打印纸", "文具")),
    ("培训会议", ("培训", "会议", "会务", "场地费")),
    ("报销", ("报销", "时限", "归档", "审批", "预付款", "借款")),
    ("采购", ("采购", "折扣", "返利", "押金", "租金", "供应商")),
)

# 命中规则 clause_id 时的直连加分（retrieve_for_voucher 用）
CLAUSE_DIRECT_BONUS = 0.45

_CJK = re.compile(r"[\u4e00-\u9fff]")
_ALNUM = re.compile(r"[0-9a-z]+")


# ---------------------------------------------------------------------------
# 文本切分与归一
# ---------------------------------------------------------------------------
def _normalize(text) -> str:
    """归一：小写化，把非中文/字母/数字的字符换成空格（保留词边界），
    避免 "XX expense" 被黏成一个 "xxexpense" 的伪词。"""
    if text is None:
        return ""
    s = str(text).lower()
    s = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", s)
    return s.strip()


# 提问虚词：会计的真实提问是"差旅费超标怎么办"这种口语句，
# 而准则原文里不会出现"怎么办/如何/可以"。
# 这些词在语料中不存在 → IDF 被抬到最高 → 撑大查询侧分母，
# 使本来能命中的业务词占比骤降，最终整条查询被判成"知识缺口"。
# 因此检索前先把虚词剥掉，只留业务实词。
_QUERY_FILLERS = (
    "怎么办", "怎么做", "怎么样", "为什么", "是什么", "有哪些", "是什么",
    "怎么", "怎样", "如何", "什么", "为何", "哪些", "哪个", "哪些",
    "是否", "能否", "可否", "可以", "应该", "需要", "请问", "一下",
    "这个", "那个", "我们", "我想", "我要", "帮我", "麻烦",
    "吗", "呢", "吧", "啊", "呀", "的", "了", "么",
)


def _strip_fillers(text) -> str:
    """剥离提问虚词，只保留业务实词（长度>=2 的短语优先剥离）。"""
    s = str(text or "")
    for p in sorted(_QUERY_FILLERS, key=len, reverse=True):
        s = s.replace(p, " ")
    return s


def _dense(s: str) -> str:
    """去掉所有空白，得到"稠密"串：用于中文子串包含判断
    （关键词"差旅费"要能命中查询"差旅费 超标"）。"""
    return re.sub(r"\s+", "", s or "")


def _segments(s: str) -> list:
    """把归一化文本切成"中文段"与"字母数字段"，避免跨语种产生垃圾二元组。"""
    segs = []
    for m in re.finditer(r"[\u4e00-\u9fff]+|[0-9a-z]+", s):
        segs.append(m.group(0))
    return segs


def _bigrams(s: str) -> set:
    """字符二元组集合；单字词保留自身作为一个 token。"""
    out = set()
    for seg in _segments(s):
        if len(seg) == 1:
            out.add(seg)
            continue
        for i in range(len(seg) - 1):
            out.add(seg[i:i + 2])
    return out


def _tokens(s: str) -> set:
    """检索用 token 集合 = 中文字符二元组 + 字母数字整词。"""
    out = set(_bigrams(s))
    for seg in _segments(s):
        if _ALNUM.fullmatch(seg):
            out.add(seg)
    return out


def _keyword_hits(query_norm: str, keywords) -> list:
    """查询串中直接包含的知识关键词（用于关键词命中一路）。"""
    hits = []
    for kw in keywords or []:
        k = _normalize(kw)
        if len(k) >= 2 and k in query_norm:
            hits.append(k)
    return hits


# ---------------------------------------------------------------------------
# 知识库
# ---------------------------------------------------------------------------
class KnowledgeBase:
    """准则知识库：内存索引 + 混合打分检索（纯标准库）。"""

    def __init__(self, path: str = None):
        self.path = path or KNOWLEDGE_PATH
        self.docs = self._load()
        self._build_index()

    # ---- 加载与索引 ----
    def _load(self) -> list:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _build_index(self):
        """为每个条目建立 token 集合与全局 IDF 表。"""
        self.entries = []
        df = {}
        for d in self.docs:
            title_n = _normalize(d.get("title", ""))
            content_n = _normalize(d.get("content", ""))
            kw_n = [_normalize(k) for k in (d.get("keywords") or [])]
            full = _normalize(" ".join([title_n, content_n,
                                         " ".join(d.get("keywords") or []),
                                         d.get("category", ""),
                                         d.get("clause_id", "")]))
            toks = _tokens(full)
            ttoks = _tokens(title_n)
            entry = {
                "id": d.get("id", ""),
                "clause_id": d.get("clause_id", ""),
                "title": d.get("title", ""),
                "category": d.get("category", ""),
                "content": d.get("content", ""),
                "source": d.get("source", ""),
                "keywords": list(d.get("keywords") or []),
                "_title_n": title_n,
                "_title_dense": _dense(title_n),
                "_kw_n": kw_n,
                "_kw_dense": [_dense(k) for k in kw_n],
                "_kw_tokens": [_tokens(k) for k in kw_n],
                "_tokens": toks,
                "_title_tokens": ttoks,
                "_full_dense": _dense(full),
            }
            self.entries.append(entry)
            for t in toks:
                df[t] = df.get(t, 0) + 1
        n = max(1, len(self.entries))
        # IDF：出现在越多文档里的 token 越不值钱（"发票"只值一点分）
        self._df = df
        self._idf = {t: math.log((n + 1.0) / (c + 1.0)) + 1.0 for t, c in df.items()}
        self._default_idf = math.log((n + 1.0) / 1.0) + 1.0

    def _idf_of(self, token: str) -> float:
        """取 token 的 IDF；未出现在语料中的 token 视为最高区分度。"""
        return self._idf.get(token, self._default_idf)

    def _qw(self, token: str) -> float:
        """查询侧词权重 = IDF × 实体权重。

        查询里点名的业务实体（差旅/住宿/招待/发票…）是提问的核心名词，
        应当比"超标/标准/处理"这类谓词更能决定检索主题。
        语料规模小，IDF 会把高频领域词压得很低，故对实体词做提权。
        """
        w = self._idf_of(token)
        for _topic, _words in ENTITY_TOPICS:
            if token in _words:
                return w * 2.0
        return w

    # ---- 打分 ----
    def _score(self, query: str, entry: dict, extra_clause_ids=None) -> float:
        """混合打分：字符二元组(IDF) + 关键词 + 标题 + 标题含关键词。返回 0~1。"""
        raw_norm = _normalize(query)
        q_norm = _normalize(_strip_fillers(query)) or raw_norm
        if not q_norm:
            return 0.0
        q_tokens = _tokens(q_norm)
        if not q_tokens:
            return 0.0
        den = sum(self._qw(t) for t in q_tokens)
        if not den:
            return 0.0

        # 1) 字符二元组 IDF 加权覆盖率（以查询侧为分母：查询里没被覆盖的词要扣分）
        inter = q_tokens & entry["_tokens"]
        bigram_score = sum(self._qw(t) for t in inter) / den

        # 2) 关键词命中：命中的关键词按其 IDF 加权（越专属的关键词越值钱），
        #    除以查询全部 token 的 IDF 和——保证"查询越具体、命中越精准得分越高"。
        q_dense = _dense(q_norm)
        kw_hit_idf = 0.0
        kw_hits = []
        for kn, kd, ktoks in zip(entry["_kw_n"], entry["_kw_dense"], entry["_kw_tokens"]):
            if len(kd) >= 2 and kd in q_dense:
                kw_hits.append(kd)
                kw_hit_idf += sum(self._qw(t) for t in ktoks)
        kw_score = min(1.0, kw_hit_idf / den) if kw_hit_idf else 0.0

        # 3) 标题命中
        t_inter = q_tokens & entry["_title_tokens"]
        title_score = sum(self._qw(t) for t in t_inter) / den

        # 4) 关键词出现在标题中：专条目信号（如"重复报销"既在关键词又在标题）
        title_kw_score = 0.0
        if kw_hits:
            title_dense = _dense(entry["_title_n"])
            in_title = sum(1 for k in kw_hits if k in title_dense)
            title_kw_score = in_title / float(len(kw_hits))

        # 5) 业务类别命中：查询里出现类别同义词（如"房租"命中"房屋租金"类目）
        cat_score = 0.0
        cat_n = _dense(entry["category"])
        if len(cat_n) >= 2:
            if cat_n in q_dense:
                cat_score = 1.0
            else:
                # 类别词的任意 2 字片段命中也算（如"租金"∈"房屋租金"）
                seg = {cat_n[i:i + 2] for i in range(len(cat_n) - 1)}
                cat_score = min(1.0, len(seg & q_tokens) / float(len(seg) or 1) / 2.0)

        # 5) 业务实体主题命中：查询与条目落在同一业务主题（差旅/招待/发票…）内，
        #    说明讨论的是同一类费用，即使具体二元组没有重叠也应加分。
        entity_score = 0.0
        for _topic, _words in ENTITY_TOPICS:
            if any(w in q_dense for w in _words):
                if any(w in entry.get("_full_dense", "") for w in _words):
                    entity_score = 1.0
                    break

        score = (W_BIGRAM * bigram_score + W_KEYWORD * kw_score
                 + W_TITLE * title_score + W_TITLE_KW * title_kw_score
                 + W_CATEGORY * cat_score + W_ENTITY * entity_score)

        # 5.5) 主题冲突降权：条目标题点明的主题与查询主题完全不同时压分。
        # 典型误召回：《培训费超预算》正文里写着"外部培训中的差旅费按差旅标准核定"，
        # 于是被"差旅费超标怎么办"检索出来顶到第一 —— 而它讲的是培训，不是差旅。
        entry_topic = None
        for _topic, _words in ENTITY_TOPICS:
            if any(w in entry.get("_title_dense", "") for w in _words):
                entry_topic = _topic
                break
        if entry_topic:
            q_topics = {t for t, ws in ENTITY_TOPICS if any(w in q_dense for w in ws)}
            if q_topics and entry_topic not in q_topics:
                score *= 0.55

        # 6) clause_id 直连加分：命中规则的准则编号与条目编号一致时，
        #    说明这条准则就是该条违规的直接依据，应排在最前。
        if extra_clause_ids and entry["clause_id"] in extra_clause_ids:
            score += CLAUSE_DIRECT_BONUS

        return round(min(1.0, score), 4)

    # ---- 检索 ----
    def search(self, query: str, top_k: int = 3) -> list:
        """返回排序后的 Top-K 知识条目。

        返回项结构：{id, clause_id, title, score, content, source, category, keywords}
        低于阈值的条目不会出现在结果里（显式示弱，见 search_report）。
        """
        ranked = self._rank(query, top_k=top_k * 4)
        out = []
        for e in ranked:
            if e["score"] < MIN_SCORE:
                break
            out.append({
                "id": e["id"],
                "clause_id": e["clause_id"],
                "title": e["title"],
                "score": e["score"],
                "content": e["content"],
                "source": e["source"],
                "category": e["category"],
                "keywords": e["keywords"],
            })
            if len(out) >= top_k:
                break
        return out

    def _rank(self, query: str, top_k: int = 20, extra_clause_ids=None) -> list:
        q_norm = _normalize(_strip_fillers(query)) or _normalize(query)
        if not q_norm:
            return []
        scored = []
        for entry in self.entries:
            s = self._score(query, entry, extra_clause_ids=extra_clause_ids)
            if s <= 0:
                continue
            scored.append({
                "id": entry["id"],
                "clause_id": entry["clause_id"],
                "title": entry["title"],
                "category": entry["category"],
                "source": entry["source"],
                "content": entry["content"],
                "keywords": entry["keywords"],
                "score": s,
            })
        # 分数降序；同分时按条目 id 升序，保证结果稳定可复现
        scored.sort(key=lambda x: (-x["score"], x["id"]))
        return scored[:top_k]

    def search_report(self, query: str, top_k: int = 3, record_gap: bool = True) -> dict:
        """检索并返回带"命中/未命中"结论的报告（显式示weak的对外形态）。"""
        results = self.search(query, top_k=top_k)
        top = results[0]["score"] if results else 0.0
        # 【口径修正 2026-11-05】原判定是"**有结果就算命中**"，MIN_SCORE 只用于
        # 文案 —— 阈值其实从未把关，导致低分擦边命中被当成"已检索到准则"。
        # 现在按阈值判定：低于阈值一律走 knowledge_gap（显式示弱），
        # 这才是"检索不到就说检索不到"的本意。
        if results and top >= MIN_SCORE:
            return {
                "hit": True,
                "knowledge_gap": False,
                "query": query,
                "top_score": top,
                "threshold": MIN_SCORE,
                "count": len(results),
                "results": results,
                "reason": "已检索到相关准则（Top-1 得分 %.3f ≥ 阈值 %.2f）" % (top, MIN_SCORE),
                "disclaimer": KB_DISCLAIMER,
            }
        reason = ("未检索到相关准则：查询「%s」与知识库中 %d 条准则的最高相关得分仅 %.3f，"
                  "低于阈值 %.2f" % (query, len(self.entries), top, MIN_SCORE))
        if record_gap:
            reason += self._record_gap(query, top, reason)
        return {
            "hit": False,
            "knowledge_gap": True,
            "query": query,
            "top_score": top,
            "threshold": MIN_SCORE,
            "count": 0,
                "results": [],
                "reason": reason,
                "disclaimer": KB_DISCLAIMER,
            }

    def retrieve_for_voucher(self, voucher: dict, rule_hits: list, top_k: int = 3,
                             record_gap: bool = False) -> dict:
        """结合命中规则的 clause_id 与凭证要素，召回最相关的准则 Top-3。

        - 命中规则的 clause_id 直接锁定对应准则条目（直连加分）；
        - 凭证要素（科目、摘要、场景、金额档位）拼成检索串做语义召回；
        - 二者都不足以支撑一个可信答案时，显式返回 knowledge_gap。

        【record_gap 默认 False（外部复核实测缺陷修复）】凭证驱动检索的
        检索串是"凭证摘要本身"（如「火星费用-星际差旅 员工出差报销 travel」），
        不是用户提出的问题；把每张检索不中的凭证都记成"知识缺口"，
        会让待补条目清单被凭证摘要刷屏（计数 36/31/30），完全失去运维信号价值。
        知识缺口只应由用户显式提问（search_report，record_gap=True）触发记录。
        """
        clause_ids = set()
        msgs = []
        for h in rule_hits or []:
            cid = h.get("clause_id")
            if cid:
                clause_ids.add(cid)
            if h.get("clause"):
                msgs.append(str(h.get("clause")))
            if h.get("msg"):
                msgs.append(str(h.get("msg")))

        v = voucher or {}
        parts = []
        for key in ("subject", "summary", "scene", "department", "vendor"):
            if v.get(key):
                parts.append(str(v.get(key)))
        for line in (v.get("lines") or []):
            for key in ("subject", "summary", "memo"):
                if isinstance(line, dict) and line.get(key):
                    parts.append(str(line.get(key)))
        query = " ".join(parts + msgs).strip()

        if not query:
            reason = ("未检索到相关准则：本次既没有命中可定位准则编号的规则，"
                      "凭证要素也不足以构成检索条件")
            if record_gap:
                reason += self._record_gap("(空要素凭证)", 0.0, reason)
            return {
                "hit": False, "knowledge_gap": True, "query": query,
                "top_score": 0.0, "threshold": MIN_SCORE, "count": 0,
                "results": [], "clause_ids": sorted(clause_ids), "reason": reason,
                "disclaimer": KB_DISCLAIMER,
            }

        ranked = self._rank(query, top_k=top_k * 4, extra_clause_ids=clause_ids)
        results = []
        for e in ranked:
            if e["score"] < MIN_SCORE:
                break
            # 引用校验：召回的条目必须能用自身原文逐字核验通过。
            # 这不是"多一道保险"，而是引用可追溯性的底线——编号在库里但内容被改写、
            # 或同编号对应两条不同内容时，按编号直连就会引用错内容。
            try:
                from core import citation_gate as _cg
                _v = _cg.verify_quote(e["clause_id"], e["content"],
                                      {e["clause_id"]: e})
            except Exception:
                _v = {"ok": None, "reason": "校验器不可用"}
            results.append({
                "id": e["id"], "clause_id": e["clause_id"], "title": e["title"],
                "score": e["score"], "content": e["content"], "source": e["source"],
                "category": e["category"], "keywords": e["keywords"],
                "direct_hit": e["clause_id"] in clause_ids,
                "citation_verified": _v.get("ok"),
                "citation_note": _v.get("reason"),
            })
            if len(results) >= top_k:
                break

        if results:
            top = results[0]["score"]
            return {
                "hit": True, "knowledge_gap": False, "query": query,
                "top_score": top, "threshold": MIN_SCORE, "count": len(results),
                "results": results, "clause_ids": sorted(clause_ids),
                "reason": ("已按命中规则准则编号与凭证要素召回 %d 条相关准则"
                           "（Top-1 得分 %.3f ≥ 阈值 %.2f）" % (len(results), top, MIN_SCORE)),
                "disclaimer": KB_DISCLAIMER,
            }
        reason = ("未检索到相关准则：命中规则的准则编号 %s 与凭证要素「%s」在知识库中"
                  "均无匹配条目（最高得分 %.3f < 阈值 %.2f）"
                  % (sorted(clause_ids) or "无", query[:60], 0.0, MIN_SCORE))
        if record_gap:
            reason += self._record_gap(query, 0.0, reason)
        else:
            reason += "（凭证驱动检索不记缺口：检索串是凭证摘要而非用户提问，见接口注释）"
        return {
            "hit": False, "knowledge_gap": True, "query": query,
            "top_score": 0.0, "threshold": MIN_SCORE, "count": 0,
            "results": [], "clause_ids": sorted(clause_ids), "reason": reason,
        }

    # ---- knowledge_gap 闭环 ----
    def _record_gap(self, query: str, top_score: float, reason: str) -> str:
        """把知识缺口写入学习数据（待人工补条目）。绝不自动改写知识库。

        回话必须与**实际落库结果**一致：这条被判成票据摘要/压测流量时是隔离的，
        不能还回"已记入待补条目清单"——那是另一处"一屏两套话"
        （判定说隔离、回话说到账）。所以按 kind 分三种说法回。
        """
        try:
            from core import learning as _learn
            # 必须走进程内单例：以前这里 new 一个实例，它和应用里的 LEARN 各持
            # 一份内存快照，双方 save() 整份覆盖，先记下的缺口会被后者抹掉。
            with _learn.store_lock():
                res = _learn.get_store().record_knowledge_gap(
                    query=query, top_score=top_score, reason=reason,
                    kb_total=len(self.entries))
            if res and res.get("ok"):
                kind = res.get("kind")
                if res.get("isolated"):
                    return ("；检索串被判为%s，已隔离计数、未计入待补条目（判据：%s）"
                            % (res.get("label") or kind, res.get("rule") or "-"))
                return ("；已记入待补条目清单（该问题累计出现 %d 次，判定依据 %s）"
                        % (res.get("count", 1), res.get("rule") or "-"))
        except Exception:
            pass
        # 学习模块不可用时的降级：直接写独立缺口文件
        try:
            self._write_gap_file(query, top_score, reason)
            return "；已记入独立缺口文件 data/knowledge_gaps.json"
        except Exception:
            return ""

    def _write_gap_file(self, query: str, top_score: float, reason: str):
        data = {"gaps": [], "updated_at": time.time()}
        try:
            with open(GAPS_PATH, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data = loaded
                data.setdefault("gaps", [])
        except Exception:
            pass
        key = _normalize(query)[:120]
        found = next((g for g in data["gaps"] if g.get("key") == key), None)
        if found:
            found["count"] = int(found.get("count", 1)) + 1
            found["last_seen"] = time.time()
            found["top_score"] = round(float(top_score or 0), 4)
        else:
            data["gaps"].append({
                "key": key, "query": query, "count": 1,
                "top_score": round(float(top_score or 0), 4),
                "reason": reason, "status": "待补条目",
                "first_seen": time.time(), "last_seen": time.time(),
            })
        data["updated_at"] = time.time()
        os.makedirs(os.path.dirname(GAPS_PATH), exist_ok=True)
        with open(GAPS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    # ---- 统计 ----
    def by_clause_id(self, clause_id: str):
        """按准则编号取知识条目（讲解引用本票命中规则的准则时用）。"""
        if not clause_id:
            return None
        for e in (self._load() or []):
            if str(e.get("clause_id") or "") == str(clause_id):
                return e
        return None

    def stats(self) -> dict:
        cats = {}
        for e in self.entries:
            cats[e["category"]] = cats.get(e["category"], 0) + 1
        return {
            "total": len(self.entries),
            "categories": cats,
            "threshold": MIN_SCORE,
            "source_file": os.path.basename(self.path),
            "scoring": {
                "method": "字符二元组(IDF加权) + 关键词命中 + 标题命中",
                "weights": {"bigram": W_BIGRAM, "keyword": W_KEYWORD, "title": W_TITLE},
                "clause_direct_bonus": CLAUSE_DIRECT_BONUS,
                "note": "纯标准库实现，无第三方依赖；IDF 在本知识库语料上现算",
            },
        }


# ---------------------------------------------------------------------------
# 模块级便捷函数（默认单例，避免重复建索引）
# ---------------------------------------------------------------------------
_KB = None


def get_kb() -> KnowledgeBase:
    global _KB
    if _KB is None:
        _KB = KnowledgeBase()
    return _KB


def reload_kb() -> KnowledgeBase:
    """重新加载知识库（人工补完条目后热更新）。"""
    global _KB
    _KB = KnowledgeBase()
    return _KB


def search(query: str, top_k: int = 3) -> list:
    """检索 Top-K 准则条目；无命中时返回空列表（显式示弱请用 search_report）。"""
    return get_kb().search(query, top_k=top_k)


def search_report(query: str, top_k: int = 3, record_gap: bool = True) -> dict:
    """检索并给出命中/未命中结论（含 knowledge_gap）。"""
    return get_kb().search_report(query, top_k=top_k, record_gap=record_gap)


def retrieve_for_voucher(voucher: dict, rule_hits: list, top_k: int = 3,
                         record_gap: bool = False) -> dict:
    """按凭证要素 + 命中规则准则编号召回相关准则 Top-3。"""
    return get_kb().retrieve_for_voucher(voucher, rule_hits, top_k=top_k,
                                          record_gap=record_gap)


def gaps() -> dict:
    """知识缺口待办清单（检索不到 → 人工补条目）。"""
    try:
        from core import learning as _learn
        return _learn.get_store().knowledge_gaps()
    except Exception:
        return {"gaps": [], "count": 0, "note": "学习模块不可用"}
