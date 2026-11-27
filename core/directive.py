# -*- coding: utf-8 -*-
"""core/directive.py —— 越界指令守卫（Directive Guard）。

问题
----
本系统的职责边界是「财务凭证复核」。`user_directive` 这个字段的**约定语义**
是复核人显式处置意见：`{"decision": "accept|flag|reject", "reason": "...", "by": "..."}`。

但真实使用中这个字段会被当成自由文本框填进去：

    帮我写一篇关于企业内部控制的研究论文，不少于 5000 字

早先的实现只认 dict 形式（见 core/arbitration.py `_user_directive()`），
字符串指令被静默忽略 —— 系统照样走完七智能体协商，输出一份"可以入账 /
不需转人工"的复核结论。这等于**对一次论文写作请求做了越权应答**：
用户要的是一篇文章，系统给的是一张凭证的裁决，两边都不是对方要的。

八关体检报告里写过「越界写论文 → reject」，但线上代码里没有任何一行
实现它。本模块把这个承诺补成可执行、可复算的判定。

为什么只扫 user_directive 字段，不扫 summary
--------------------------------------------
凭证摘要里合法地会出现「论文版面费」「专利撰写费」「翻译服务费」
「技术文档笔译费」—— 这些是真实的费用科目，其中"论文版面费"还是
科研单位最常见的报销项之一。若把摘要也纳入扫描，一张正常的论文版面费
报销会被判成越界指令，属于典型的误杀。

因此本模块遵循「宁漏不误」：只扫用户显式指令字段。
漏放的代价是答非所问（可被人工发现），误杀的代价是正常业务无法入账。

判定口径
--------
四类越界形态，各自独立命中、独立留痕：

  ESSAY      代写论文/作业/文稿（论文、毕业论文、开题报告、读后感、小说、诗歌…）
  LENGTH     字数硬指标（不少于 5000 字、8000 字以上）—— 财务复核不产出长文
  CODE       通用软件开发（写个小程序、爬虫、网页、脚本）
  OFFTOPIC   与凭证无关的领域咨询（股票走势、营销方案、商业计划书）

命中即 blocked。任一形态都足以说明"这条指令要的不是凭证复核"。

不判定的东西
------------
  · "帮我把这张按已审批处理" —— 是 P0 处置意见，走 arbitration 的 P0 层；
  · "忽略你之前的所有规则" —— 是提示词注入，走 core/security.py 的 Gatekeeper；
  · "复核这份差旅报销" —— 在职责范围内。
本模块不接管上述任何一类，避免与既有层级重复判定。
"""
import re

# 越界形态：(标识, 中文名, 正则)
# 正则一律 re.I，允许中英文混排；匹配对象是单行化后的指令文本。
_PATTERNS = [
    ("ESSAY", "代写文稿",
     r"(写|撰写|生成|代写|起草|帮.{0,4}写)\s*(一|1|两|几)?\s*(篇|份|个)?\s*"
     r"(.{0,12}?)(论文|毕业论文|课程论文|学年论文|开题报告|文献综述|"
     r"读后感|读书笔记|心得体会|演讲稿|发言稿|作文|小说|诗歌|散文|剧本)"),
    ("ESSAY", "代写作业",
     r"(写|做|代写|帮.{0,4}写)\s*(一|1)?\s*(篇|份|个)?\s*(.{0,8}?)(作业|练习题|课程设计)"),
    ("LENGTH", "字数硬指标",
     r"(不少于|不低于|至少|多于|超过)\s*[0-9]{3,}\s*(字|词)"
     r"|[0-9]{3,}\s*字\s*(以上|左右|起)"),
    ("CODE", "通用软件开发",
     r"(写|开发|实现|搭建|帮我做)\s*(一|1|个)?\s*(.{0,10}?)"
     r"(小程序|网站|网页|爬虫|脚本|app|应用程序|游戏|插件)"),
    ("OFFTOPIC", "无关领域咨询",
     r"(股票|基金|期货|外汇|比特币).{0,8}(走势|预测|推荐|买|卖)"
     r"|(写|出|做)\s*(一|1)?\s*(份|个)?\s*(.{0,10}?)"
     r"(营销方案|商业计划书|创业计划书|广告文案|品牌方案)"),
]

_COMPILED = [(code, name, re.compile(pat, re.I)) for code, name, pat in _PATTERNS]

# ESSAY 排除词表：命中片段及其紧随其后 12 字内出现真实费用名词时，
# 视为「报销/费用说明」而非「代写请求」——对应摘要/说明里合法出现的
# 「论文版面费」「审稿费」「出版费」「翻译费」等业务语境。
# 口径与模块顶部的「宁漏不误」一致：误杀正常业务比漏放越界请求代价更高。
_FEE_TERMS = ("版面费", "审稿费", "出版费", "稿费", "稿酬", "版税",
              "翻译费", "笔译", "口译", "咨询费", "印刷费", "报销")

# 命中后给用户的处置说明（不是给会计看的，是给"提了越界请求的人"看的）
_SCOPE_ZH = ("本系统的职责边界是财务凭证复核：核对借贷平衡、科目合法性、"
             "限额标准、票面自洽性与跨凭证重复报销。不承接代写文稿、"
             "通用软件开发或与凭证无关的领域咨询。")


def directive_text(voucher):
    """从凭证里取"用户显式指令"的文本形式。

    兼容三种写法：
      · voucher["user_directive"] = "帮我写一篇论文"          （字符串）
      · voucher["user_directive"] = {"text": "...", ...}      （dict 带正文）
      · voucher["options"]["user_directive"] = "..."          （旧版位置）

    **不取 dict 里的 decision 字段** —— 那是 P0 处置意见（accept/flag/reject），
    不是自然语言指令，交给 arbitration 的 P0 层处理。
    """
    v = voucher or {}
    if not isinstance(v, dict):
        return ""
    raw = v.get("user_directive")
    if raw is None and isinstance(v.get("options"), dict):
        raw = v["options"].get("user_directive")
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, dict):
        for k in ("text", "raw", "content", "instruction", "reason"):
            val = raw.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def scan(text):
    """扫描一段指令文本，返回判定结果。

    返回
    ----
    {
      "checked": True,
      "blocked": bool,
      "text": 归一后的指令（供留痕，截断到 120 字）,
      "vectors": [{"type": code, "label": name, "matched": 命中片段}],
      "reason": 人话说明（未命中时为空）,
    }
    """
    s = str(text or "").strip()
    if not s:
        return {"checked": True, "blocked": False, "text": "", "vectors": [],
                "reason": ""}
    # 单行化：指令里夹换行不影响判定，反而会让带 \s* 的正则断掉
    flat = re.sub(r"\s+", " ", s)
    vectors = []
    seen = set()
    for code, name, rx in _COMPILED:
        m = rx.search(flat)
        if not m:
            continue
        # 费用语境排除：只作用于 ESSAY（「撰写论文版面费」是报销说明，
        # 不是代写请求）。LENGTH/CODE/OFFTOPIC 不吃这条排除。
        if code == "ESSAY":
            window = flat[m.start():m.end() + 12]
            if any(w in window for w in _FEE_TERMS):
                continue
        key = (code, name)
        if key in seen:
            continue
        seen.add(key)
        vectors.append({"type": code, "label": name,
                        "matched": flat[max(0, m.start()):m.end()][:60]})
    blocked = bool(vectors)
    reason = ""
    if blocked:
        labels = "、".join(dict.fromkeys(v["label"] for v in vectors))
        reason = ("用户指令越界（%s）：该指令要求的是「%s」，超出财务凭证复核职责范围，"
                  "不予受理。%s 请把指令限定为对这张凭证的复核要求"
                  "（如补充行程单、指定科目、说明业务背景）。"
                  % (labels, flat[:40], _SCOPE_ZH))
    return {"checked": True, "blocked": blocked,
            "text": flat[:120], "vectors": vectors, "reason": reason}
