"""
core/auditrecord.py —— 结构化审计留痕（可重放）

评委要求："审计留痕要可重放"，每条复核建议存：
{
  "case_id":"VT-20261102-001",
  "input_hash":"...",
  "rule_hits":["TR-012","TR-031"],
  "agent_traces":{"extractor":"...","policy":"...","auditor":"..."},
  "arbitration":"采用风险员意见，依据审批单#3",
  "model":"deepseek-chat",
  "confidence":0.83,
  "human_signoff":null
}

本模块负责生成这份记录，并提供**重放校验**：
  · input_hash —— 对输入凭证做 SHA256，换一个字节结论就不该变；
  · replay     —— 存下可重放的指纹（结论/置信度/命中规则/各角色立场），
                  重跑同一条凭证后比对，指纹一致即判定"可重放"。

model 一栏如实标注：本项目当前 LLM 未配置真实凭据，走的是启发式通道，
所以 model 写 "heuristic" 而不是编一个模型名。
"""
import hashlib
import json
import time

ROLE_KEYS = ["gatekeeper", "extractor", "rulekeeper", "tutor",
             "auditor", "challenger", "nexent"]


def _sha(obj):
    """对输入做稳定哈希（排序键 + 去空白），保证同输入同哈希。"""
    s = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def input_fingerprint(voucher):
    """从凭证里抽出参与判定的字段，算输入哈希。

    只取真正影响判定的部分（金额/科目/场景/摘要/分录/选项），
    不含时间戳、文件名等无关项 —— 否则同一条票重跑哈希会变，失去意义。
    """
    v = voucher or {}
    payload = {
        "amount": v.get("amount"),
        "subject": v.get("subject"),
        "scene": v.get("scene"),
        "summary": v.get("summary"),
        "options": v.get("options") or {},
        "lines": [
            {"summary": (l or {}).get("summary"),
             "debit": (l or {}).get("debit"),
             "credit": (l or {}).get("credit")}
            for l in (v.get("lines") or [])
        ],
    }
    return _sha(payload)


def _model_name(result):
    """如实标注本次判定用的模型通道。"""
    cost = result.get("cost_log") or {}
    used = cost.get("model_used") or []
    if used:
        return ", ".join(str(m) for m in used[:3])
    if cost.get("llm_invoked"):
        return "llm"
    return "heuristic"


def _agent_traces(result):
    """各角色的立场轨迹（谁说了什么、置信多少）。"""
    views = result.get("agent_views") or {}
    out = {}
    for k in ROLE_KEYS:
        v = views.get(k)
        if not v:
            continue
        out[k] = {
            "position": v.get("position"),
            "confidence": round(float(v.get("confidence") or 0), 3),
            "note": str(v.get("note") or "")[:300],
            "excluded_from_vote": bool(v.get("excluded_from_vote")),
            "authority_violation": (v.get("authority_violation") or {}).get("forbidden"),
        }
    return out


def _arbitration_text(result):
    """仲裁结论一句话：采纳谁、依据什么。"""
    dv = result.get("divergence") or {}
    arb = dv.get("arbitration") or {}
    rb = result.get("resolved_by") or {}
    parts = []
    if rb.get("name"):
        parts.append("按 %s（%s）收敛" % (rb.get("name"), rb.get("level")))
    reason = arb.get("reason") or result.get("reject_reason") or ""
    if reason:
        parts.append(str(reason)[:200])
    return "；".join(parts) if parts else "（无仲裁记录）"


def _replay_fingerprint(result):
    """可重放指纹：只取影响结论的量。"""
    hits = result.get("rule_hits") or []
    cands = ((result.get("subject_recommendation") or {}).get("candidates") or [])
    top = cands[0] if cands else {}
    views = result.get("agent_views") or {}
    return {
        "decision": result.get("decision"),
        "confidence": round(float(result.get("confidence") or 0), 3),
        "rule_ids": sorted(str(h.get("rule_id")) for h in hits if h.get("rule_id")),
        "top_subject": top.get("subject"),
        "top_score": round(float(top.get("confidence") or 0), 3),
        "positions": {k: (views.get(k) or {}).get("position") for k in ROLE_KEYS
                      if k in views},
        "resolved_by": (result.get("resolved_by") or {}).get("level"),
    }


def build_record(session_id, voucher, result, case_id, tenant="tenant_demo"):
    """生成一条结构化审计留痕记录。"""
    result = result or {}
    created = float(result.get("created_at") or time.time())
    return {
        "case_id": case_id,
        "session_id": session_id,
        "tenant": tenant or "tenant_demo",
        "created_at": created,
        "created_at_txt": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(created)),
        "input_hash": input_fingerprint(voucher),
        "rule_hits": [str(h.get("rule_id")) for h in (result.get("rule_hits") or [])
                      if h.get("rule_id")],
        "agent_traces": _agent_traces(result),
        "arbitration": {
            "text": _arbitration_text(result),
            "resolved_by": result.get("resolved_by") or {},
            "constraint_trace": result.get("constraint_trace") or [],
            "dissent_record": result.get("dissent_record") or [],
            "authority_violations": result.get("authority_violations") or [],
        },
        "model": _model_name(result),
        "confidence": round(float(result.get("confidence") or 0), 3),
        "human_signoff": None,
        "replay": _replay_fingerprint(result),
    }


def verify_replay(record, rerun_result):
    """重放校验：拿重跑结果与留痕指纹逐项比对。

    返回 {replayable, changed_fields, before, after, conclusion}
    """
    before = (record or {}).get("replay") or {}
    after = _replay_fingerprint(rerun_result or {})
    changed = []
    for k in set(list(before.keys()) + list(after.keys())):
        if before.get(k) != after.get(k):
            changed.append(k)
    ok = not changed
    return {
        "replayable": ok,
        "changed_fields": sorted(changed),
        "before": before,
        "after": after,
        "conclusion": ("重放一致：结论、置信度、命中规则、建议科目与各角色立场逐项相同，"
                       "说明本次判定不含随机采样。" if ok else
                       "重放出现差异字段：%s" % "、".join(sorted(changed))),
    }


def to_csv_row(rec):
    """导出 CSV 用的一行（拍平）。"""
    traces = rec.get("agent_traces") or {}
    trace_txt = " | ".join(
        "%s:%s(%.2f)" % (k, (v or {}).get("position"), float((v or {}).get("confidence") or 0))
        for k, v in traces.items())
    return {
        "审计单号": rec.get("case_id"),
        "会话号": rec.get("session_id"),
        "时间": rec.get("created_at_txt"),
        "输入哈希": rec.get("input_hash"),
        "命中规则": ";".join(rec.get("rule_hits") or []),
        "角色轨迹": trace_txt,
        "仲裁结论": ((rec.get("arbitration") or {}).get("text") or "")[:300],
        "拍板层位": ((rec.get("arbitration") or {}).get("resolved_by") or {}).get("level"),
        "模型通道": rec.get("model"),
        "置信度": rec.get("confidence"),
        "人工签核": rec.get("human_signoff") or "（未签核）",
    }
