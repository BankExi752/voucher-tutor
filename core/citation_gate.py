# -*- coding: utf-8 -*-
"""准则引用校验：发出的每一句引用，都必须能在知识库里逐字找到原文。

为什么需要这一层（2026-11-30 借鉴同类赛题的成熟做法后补上）：
  财务/法务类智能体最怕的不是"答不出"，而是"引用了一条并不存在的规则"。
  此前知识检索直接按 clause_id 与语义分数召回，**没有验证召回条目的原文是否真的存在**——
  知识库被改动、条目被误删、或讲解环节自己"编"了一个编号，都不会被发现。

  本模块做三件事：
    1. 编号校验：clause_id 必须真的在知识库里（不是模糊相似）；
    2. 原文校验：引用要讲的要点，必须逐字出现在该条目的 content 里；
    3. 失败即删：任一校验不过，整句引用被移除，而不是保留一个"差不多"的表述。

  这与"规则拍板、模型只解释"是同一个主张的延伸：
  规则负责判定，**引用负责可追溯**；追溯不成立时宁可不说。

设计取舍（为什么不做得更狠）：
  · 不做全文哈希比对——知识库条目允许人工修订，硬哈希会让每次修订都失效；
  · 不做语义相似度校验——相似度无法证明"逐字"，只会把错误藏得更深；
  · 校验失败不抛异常，只降级为一句话说明，保证复核主链路不中断。
"""
from __future__ import annotations

import re
import unicodedata

# 引用里常见的"包装词"，比对前应当剥掉，否则会把标点差异算成不匹配
_PUNCT = re.compile(r"[\s，。、；：（）()「」『』“”\"'·…—\-—/]+")


def _norm(s: str) -> str:
    """归一化：全角转半角 + 去标点空白，只保留可比对的实义字符。"""
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", str(s))
    return _PUNCT.sub("", s)


def verify_quote(clause_id: str, quote: str, kb_entries: dict) -> dict:
    """校验一条引用是否成立。

    参数
    ----
    clause_id : 引用的准则编号（如 CAS-DIF-001）
    quote     : 引用正文（应当来自条目 content，而不是模型自由生成）
    kb_entries: {clause_id: 条目} 的知识库索引

    返回
    ----
    {"ok": bool, "reason": str, "clause_id": ..., "matched_chars": int}
    """
    if not clause_id:
        return {"ok": False, "reason": "缺准则编号", "clause_id": None, "matched_chars": 0}
    entry = kb_entries.get(clause_id)
    if entry is None:
        return {"ok": False, "reason": "编号在知识库中不存在", "clause_id": clause_id,
                "matched_chars": 0}
    body = _norm(entry.get("content"))
    if not body:
        return {"ok": False, "reason": "条目原文为空，无法逐字核验", "clause_id": clause_id,
                "matched_chars": 0}
    q = _norm(quote)
    if not q:
        return {"ok": False, "reason": "引用正文为空", "clause_id": clause_id, "matched_chars": 0}
    if q in body:
        return {"ok": True, "reason": "逐字匹配原文", "clause_id": clause_id,
                "matched_chars": len(q)}
    return {"ok": False, "reason": "引用与原文不逐字一致", "clause_id": clause_id,
            "matched_chars": 0}


def build_index(entries) -> dict:
    """把知识库列表转成 {clause_id: entry}，便于 O(1) 校验。"""
    idx = {}
    for e in entries or []:
        cid = (e or {}).get("clause_id")
        if cid:
            idx[cid] = e
    return idx


def filter_citations(citations, kb_entries) -> dict:
    """批量校验，返回 {kept: [...], dropped: [...], all_ok: bool}。

    citations 形如 [{"clause_id":..., "quote":..., ...}]。
    被丢弃的条目保留原因，便于在审计链里说明"为什么这句没写"。
    """
    idx = kb_entries if isinstance(kb_entries, dict) else build_index(kb_entries)
    kept, dropped = [], []
    for c in citations or []:
        cid = (c or {}).get("clause_id")
        quote = (c or {}).get("quote") or (c or {}).get("content") or ""
        res = verify_quote(cid, quote, idx)
        if res["ok"]:
            kept.append({**c, "verified": True})
        else:
            dropped.append({**c, "verified": False, "drop_reason": res["reason"]})
    return {"kept": kept, "dropped": dropped, "all_ok": not dropped}


def gate(sentences, kb_entries) -> dict:
    """把"带引用的句子"过一遍闸：引用不成立的整句删除。

    sentences 形如 [{"text": "...", "clause_id": "...", "quote": "..."}]。
    返回 {kept_text: [...], removed: [...], stats: {...}}。
    """
    idx = kb_entries if isinstance(kb_entries, dict) else build_index(kb_entries)
    kept_text, removed = [], []
    for s in sentences or []:
        cid = (s or {}).get("clause_id")
        if not cid:
            # 不带引用的说明性文字直接放行（它不声称依据）
            kept_text.append(s.get("text", ""))
            continue
        res = verify_quote(cid, (s or {}).get("quote") or (s or {}).get("text", ""), idx)
        if res["ok"]:
            kept_text.append(s.get("text", ""))
        else:
            removed.append({"text": s.get("text", ""), "clause_id": cid,
                            "reason": res["reason"]})
    total = len([s for s in (sentences or []) if (s or {}).get("clause_id")])
    return {
        "kept_text": kept_text,
        "removed": removed,
        "stats": {"cited": total, "kept": total - len(removed),
                  "removed": len(removed),
                  "pass_rate": round((total - len(removed)) / total, 4) if total else None},
    }
