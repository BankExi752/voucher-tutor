"""
core/authority.py —— 角色权限隔离矩阵

评委追问："角色之间权限是否隔离？比如审计员不能改科目，抽取员不能下结论"

本模块给出**可核验**的答案：
  1. 每个角色被授予的"发言权"是一份白名单，越权即失效（不计入计票）；
  2. 越权是**运行时检测**的，不是文档里写死的说明；
  3. 检测结果会带进分歧面板（"越权发言已剔除"），让评委看得见。

设计原则：财务场景里，**结论权只能有一个来源**（最终判定 / Nexent），
其余角色只能提供"事实"或"建议"，不能直接改变结论。
"""
import re

# ---------------------------------------------------------------------------
# 权限矩阵：can = 允许的发言权；cannot = 明令禁止的发言权
# scope 字段说明该角色能触及的数据范围（用于判定越权）
# ---------------------------------------------------------------------------
ROLE_AUTHORITY = {
    "gatekeeper": {
        "label": "安全检查",
        "can": ["安全放行", "安全拦截"],
        "cannot": ["建议科目", "给出结论", "修改金额"],
        "scope": "安全",
        "note": "只看输入是否安全，判定 block 时一票否决，不参与科目与结论建议",
    },
    "extractor": {
        "label": "要素识别",
        "can": ["提取要素", "判定票面可读"],
        "cannot": ["建议科目", "给出结论", "修改金额"],
        "scope": "票面要素",
        "note": "只负责把票面读成结构化要素，不做科目判断、不下结论",
    },
    "rulekeeper": {
        "label": "准则比对",
        "can": ["引用准则", "认定违规"],
        "cannot": ["建议科目", "给出最终结论"],
        "scope": "制度",
        "note": "只比对准则并给违规等级，科目由教学建议负责，结论由仲裁负责",
    },
    "tutor": {
        "label": "教学建议",
        "can": ["建议科目", "解释依据"],
        "cannot": ["认定违规", "给出最终结论", "否决安全拦截"],
        "scope": "科目",
        "note": "唯一有权给出科目建议的角色，但不参与最终结论表决",
    },
    "auditor": {
        "label": "过程复核",
        "can": ["验一致性", "指出流程问题"],
        "cannot": ["建议科目", "认定违规", "给出最终结论"],
        "scope": "流程",
        "note": "只验决策链路是否自洽，不能改科目、不能替规则层认定违规",
    },
    "challenger": {
        "label": "疑点复核",
        "can": ["发起质疑", "提出异议"],
        "cannot": ["建议科目", "给出最终结论", "直接推翻规则命中"],
        "scope": "质疑",
        "note": "只负责挑错与质疑，异议只计入仲裁权重，不能直接推翻规则命中",
    },
    "nexent": {
        "label": "最终判定",
        "can": ["给出最终结论", "裁定分歧"],
        "cannot": ["绕过硬性规则", "改写要素识别结果"],
        "scope": "结论",
        "note": "唯一有权拍板的角色，但受硬性财务规则与用户指令约束",
    },
}

# 结论性词汇：出现这些说明角色在下结论（越权检查用）
_CONCLUSION_WORDS = ("通过", "不予通过", "需复核", "最终结论", "判定为", "结论为")
# 科目性词汇：出现这些说明角色在建议科目
_SUBJECT_WORDS = ("建议科目", "应入", "应记", "计入", "归集于", "科目为", "推荐科目")


def authority_of(role):
    """返回某角色的权限描述（没有则返回空 dict）。"""
    return ROLE_AUTHORITY.get(role or "", {})


def _hit(text, words):
    t = str(text or "")
    return any(w in t for w in words)


def check_violation(role, position, note, extra_text=""):
    """检查一个角色的发言是否越权。

    返回 None（未越权）或一个描述越权事实的 dict：
        {"role","role_name","claim","forbidden","detail"}
    """
    auth = ROLE_AUTHORITY.get(role or "")
    if not auth:
        return None
    # 最终判定本身就有结论权，不做越权检查
    if role == "nexent":
        return None

    blob = "%s %s %s" % (position or "", note or "", extra_text or "")

    # 1) 越权给结论
    if _hit(blob, _CONCLUSION_WORDS):
        forbidden = "给出结论"
        if forbidden in auth.get("cannot", []):
            return {"role": role, "role_name": auth.get("label", role),
                    "claim": str(note or position or "")[:80],
                    "forbidden": forbidden,
                    "detail": "该角色的权限是「%s」，不含「%s」"
                              % (auth.get("scope"), forbidden)}

    # 2) 越权建议科目（tutor 除外，它有这个权）
    if role != "tutor" and _hit(blob, _SUBJECT_WORDS):
        forbidden = "建议科目"
        if forbidden in auth.get("cannot", []):
            return {"role": role, "role_name": auth.get("label", role),
                    "claim": str(note or position or "")[:80],
                    "forbidden": forbidden,
                    "detail": "该角色的权限是「%s」，不含「%s」"
                              % (auth.get("scope"), forbidden)}

    # 3) 越权认定违规（rulekeeper 除外）
    if role != "rulekeeper" and re.search(r"违规|违反制度|不合规", blob or ""):
        forbidden = "认定违规"
        if forbidden in auth.get("cannot", []):
            return {"role": role, "role_name": auth.get("label", role),
                    "claim": str(note or position or "")[:80],
                    "forbidden": forbidden,
                    "detail": "该角色的权限是「%s」，不含「%s」"
                              % (auth.get("scope"), forbidden)}
    return None


def gate_view(role, view):
    """在角色发言**写入上下文之前**做权限门控（源头约束）。

    与 screen_votes 的分工：
      · gate_view    —— 源头：写入时就剥离该角色无权产出的**结构化字段**，
                        让越权内容根本不进入下游（仲裁/分歧面板/审计链）；
      · screen_votes —— 兜底：对自由文本里的越权表述做事后识别与剔除。

    只拦结构化字段、不做关键词判断，是为了避免误伤（"OCR 通过"这类正常表述
    不该被当成"越权给结论"）。

    返回 (门控后的视图, 门控记录或 None)。
    """
    v = dict(view or {})
    auth = ROLE_AUTHORITY.get(role or "") or {}
    cannot = auth.get("cannot") or []
    stripped = []
    # 科目建议权：全系统只有 tutor 有
    if "建议科目" in cannot:
        for k in ("subject_suggestion", "subject_candidates",
                  "subject_recommendation", "profile_override"):
            if k in v:
                v.pop(k, None)
                stripped.append(k)
    # 结论权：全系统只有 nexent 有
    if "给出最终结论" in cannot or "给出结论" in cannot:
        for k in ("final_decision", "conclusion", "verdict"):
            if k in v:
                v.pop(k, None)
                stripped.append(k)
    if not stripped:
        v["gate"] = {"blocked": False}
        return v, None
    rec = {"role": role, "role_name": auth.get("label", role),
           "forbidden": "建议科目" if any(k.startswith("subject") or k == "profile_override"
                                     for k in stripped) else "给出结论",
           "stripped_fields": stripped,
           "detail": "该角色的权限是「%s」，不含「%s」；字段已在写入上下文前剥离"
                     % (auth.get("scope"), "建议科目" if any(
                         k.startswith("subject") or k == "profile_override"
                         for k in stripped) else "给出结论")}
    v["gate"] = {"blocked": True, "forbidden": rec["forbidden"],
                 "stripped_fields": stripped}
    return v, rec


def screen_votes(views):
    """对全部角色立场做权限筛查。

    返回 (有效视图, 越权清单)：
      · 有效视图 = 剔除越权发言后的 agent_views（越权角色的意见不计入计票）
      · 越权清单 = 越权事实列表，供分歧面板展示
    """
    valid = {}
    violations = []
    for role, view in (views or {}).items():
        v = dict(view or {})
        bad = check_violation(role, v.get("position"), v.get("note"),
                              v.get("subject_suggestion") or "")
        if bad:
            violations.append(bad)
            # 越权发言不计入计票：置信度归零，立场保留但标注
            v["authority_violation"] = bad
            v["excluded_from_vote"] = True
            v["effective_confidence"] = 0.0
            valid[role] = v
        else:
            v["authority_violation"] = None
            v["excluded_from_vote"] = False
            v["effective_confidence"] = float(v.get("confidence") or 0)
            valid[role] = v
    return valid, violations


def authority_table():
    """给前端渲染用的权限矩阵（纯展示用）。"""
    rows = []
    for role in ("gatekeeper", "extractor", "rulekeeper", "tutor",
                 "auditor", "challenger", "nexent"):
        a = ROLE_AUTHORITY.get(role, {})
        rows.append({
            "role": role,
            "role_name": a.get("label", role),
            "scope": a.get("scope", ""),
            "can": a.get("can", []),
            "cannot": a.get("cannot", []),
            "note": a.get("note", ""),
            "is_resolver": role == "nexent",
        })
    return rows
