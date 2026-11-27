"""
core/auditpdf.py —— 审计底稿导出（PDF）。

为什么要能做 PDF：会计复核的结论最终要进凭证档案。《会计档案管理办法》要求
形成可追溯、可审计的检查记录：谁在什么时间、依据哪一条制度、看过哪些字段、
得出什么结论、以及这条记录能不能被事后篡改。因此底稿必须包含：
  ① 复核对象与时间（凭证号 / 会话号 / 复核时间）
  ② 参与复核的角色链路与各自立场（不是一句"AI 判定通过"）
  ③ 每一步的决策依据（规则编号、条款原文、判断口径、整改要求、NaN、NaN…）
  ④ 成本留痕（本次调用了几级模型、花了多少钱）
  ⑤ 哈希封存信息（链序号 / SHA256 / 前序哈希 / 时间戳）
  ⑥ 电子签名栏（复核人、复核日期、归档编号）

中文字体说明：reportlab 内置 CID 字体 STSong-Light 可直接输出简体中文；
若运行环境没装 reportlab，自动降级为导出的 HTML（可打印成 PDF），
降级会在返回体里标注 degrade=True，不做"看起来像 PDF"的伪装。
"""
import datetime
import html as html_lib
import io
import os
import time

PDF_OK = True
try:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                    TableStyle, PageBreak)
except Exception:          # 环境无 reportlab：走 HTML 降级（下面 audit_html）
    PDF_OK = False


def _esc(s):
    return html_lib.escape(str(s if s is not None else ""))


def _fmt_ts(ts):
    try:
        if isinstance(ts, str):
            return ts
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


# ---------------------------------------------------------------------------
# 数据组装：把一次复核的完整证据链整理成结构化章节
# ---------------------------------------------------------------------------
def build_dossier(session_id, result, audit_node=None, approval=None, tenant=""):
    """组装底稿数据结构（PDF 与 HTML 两条渲染路径共用）。"""
    hits = result.get("rule_hits") or []
    views = result.get("agent_views") or {}
    cost = result.get("cost_log") or {}
    rec = (result.get("subject_recommendation") or {})
    cands = rec.get("candidates") or result.get("candidates") or []
    sec = result.get("security") or {}
    chain = audit_node or {}

    decision_map = {"accept": "通过（绿条）", "flag": "存疑待核（黄条）", "reject": "拒识转人工（红条）"}
    d = result.get("decision", "")
    # 1. 凭证概览
    overview = [
        ("会话 / 凭证编号", session_id or "-"),
        ("归属租户", tenant or "-"),
        ("复核结论", decision_map.get(d, d or "-")),
        ("综合置信度", "%.3f" % float(result.get("confidence") or 0)),
        ("不确定性", "%.3f" % float(result.get("uncertainty") or 0)),
        ("拒识原因", result.get("reject_reason") or "（无）"),
        ("复核完成时间", time.strftime("%Y-%m-%d %H:%M:%S")),
    ]
    # 2. 角色链路
    ROLE_LABELS = {
        "gatekeeper": "Gatekeeper（安全门）", "extractor": "Extractor（识别）",
        "rulekeeper": "RuleKeeper（准则）", "tutor": "Tutor（讲解）",
        "auditor": "Auditor（复核）", "challenger": "Challenger（质疑）", "nexent": "Nexent（仲裁）",
        # 容错：历史 / 异常键名归一，避免底稿出现 tumor / nexcent 之类错名
        "tumor": "Tutor（讲解）", "nexcent": "Nexent（仲裁）",
    }
    roles = []
    for name, v in views.items():
        roles.append((ROLE_LABELS.get(name, name), v.get("position", ""), "%.2f" % float(v.get("confidence") or 0),
                      (v.get("note") or "")[:120]))
    # 3. 规则依据
    rule_rows = []
    for h in hits:
        rule_rows.append((
            h.get("rule_id", "-"), h.get("clause", "") or h.get("rule_id", ""),
            h.get("severity", ""), h.get("msg", ""),
            h.get("basis", "") or "—", h.get("human_effect", "") or "—",
            h.get("fix_hint", "") or "—"))
    # 4. 科目建议
    subj_rows = []
    for c in (cands or [])[:5]:
        if isinstance(c, dict):
            # 兼容不同版本：score 与 confidence 二选一，避免底稿里科目评分全显示 0.0%
            sc = c.get("score")
            if sc is None:
                sc = c.get("confidence")
            try:
                sc = float(sc or 0)
            except Exception:
                sc = 0.0
            sc_txt = ("%.1f%%" % (sc * 100)) if sc <= 1 else str(sc)
            # 依据优先取 basis；决策树候选没有 basis 时退回 why（推荐理由），再退到证据摘要
            basis = c.get("basis") or c.get("why") or ""
            if not basis:
                ev = c.get("evidence")
                if isinstance(ev, dict):
                    bits = ev.get("notes") or []
                    basis = "；".join(str(b) for b in bits[:3])
            subj_rows.append((c.get("subject", "-"), sc_txt, basis or "—"))
    # 5. 成本留痕
    cost_rows = [
        ("大模型调用次数", str(cost.get("llm_invoked", 0))),
        ("本次 token 用量", str(cost.get("total_tokens", 0))),
        ("本次金额（元）", "%.6f" % float(cost.get("api_cost_yuan") or 0)),
        ("使用模型", ",".join(cost.get("model_used") or []) or "未调用大模型（确定性通道）"),
    ]
    # 6. 哈希封存
    chain_rows = [
        ("链序号", str(chain.get("index", "-"))),
        ("记录哈希 SHA256", str(chain.get("hash", "-"))),
        ("前序哈希", str(chain.get("prev", "-"))),
        ("时间戳机构", str((chain.get("tsa") or {}).get("type", "-"))),
        ("时间戳签名", str((chain.get("tsa") or {}).get("signature", "-"))[:64] + "…"),
        ("上链时间", _fmt_ts(chain.get("ts"))),
    ]
    # 7. 审批流转
    appr_rows = []
    if isinstance(approval, dict) and approval.get("stages"):
        for st in approval["stages"]:
            appr_rows.append((st.get("name", "-"), st.get("state", "-"),
                              st.get("actor", "-"), st.get("acted_at", "-"),
                              st.get("comment", "") or "—"))
    return {
        "title": "财务凭证智能复核审计底稿",
        "session_id": session_id,
        "overview": overview, "roles": roles, "rule_rows": rule_rows,
        "subj_rows": subj_rows, "cost_rows": cost_rows, "chain_rows": chain_rows,
        "appr_rows": appr_rows,
        "security": {"blocked": bool(sec.get("blocked")),
                     "severity": sec.get("severity", "-"),
                     "vectors": [v.get("type", "") for v in (sec.get("vectors") or [])]},
        "decision": d,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------------------
# PDF 渲染（reportlab）
# ---------------------------------------------------------------------------
_STY = {}


def _styles():
    if _STY:
        return _STY
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    base = "STSong-Light"
    _STY["title"] = ParagraphStyle("t", fontName=base, fontSize=16, leading=22, alignment=1)
    _STY["h"] = ParagraphStyle("h", fontName=base, fontSize=11.5, leading=16,
                               textColor=colors.HexColor("#0b3d91"), spaceBefore=8)
    _STY["p"] = ParagraphStyle("p", fontName=base, fontSize=9, leading=13.5)
    _STY["small"] = ParagraphStyle("s", fontName=base, fontSize=7.6, leading=10.5)
    _STY["cell"] = ParagraphStyle("c", fontName=base, fontSize=7.8, leading=10.5)
    return _STY


def render_pdf(dossier):
    st = _styles()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title="财务凭证智能复核审计底稿",
                            author="VoucherTutor v3", leftMargin=16 * mm,
                            rightMargin=16 * mm, topMargin=15 * mm, bottomMargin=15 * mm)
    story = []
    story.append(Paragraph(dossier["title"], st["title"]))
    story.append(Paragraph("本底稿依据《会计档案管理办法》《会计法》关于会计凭证审核记录的要求生成，"
                           "包含复核结论、决策依据、证据链与防篡改封存信息，可直接归入当期会计档案。",
                           st["small"]))
    story.append(Spacer(1, 6))

    def table(rows, widths, head=None):
        data = []
        if head:
            data.append([Paragraph("<b>%s</b>" % _esc(c), st["cell"]) for c in head])
        for r in rows:
            data.append([Paragraph(_esc(c), st["cell"]) for c in r])
        t = Table(data, colWidths=widths, repeatRows=1 if head else 0)
        style = [("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9aa5b1")),
                 ("VALIGN", (0, 0), (-1, -1), "TOP"),
                 ("LEFTPADDING", (0, 0), (-1, -1), 4),
                 ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                 ("TOPPADDING", (0, 0), (-1, -1), 3),
                 ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
        if head:
            style += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eff9"))]
        t.setStyle(TableStyle(style))
        return t

    story.append(Paragraph("一、复核对象与结论", st["h"]))
    story.append(table(dossier["overview"], [45 * mm, 125 * mm]))
    story.append(Spacer(1, 4))
    s = dossier["security"]
    story.append(Paragraph("安全门扫描：%s（严重级 %s，命中向量：%s）"
                           % ("已拦截" if s["blocked"] else "通过",
                              _esc(s["severity"]), _esc("、".join(s["vectors"]) or "无")),
                           st["small"]))

    story.append(Paragraph("二、多智能体复核链路（7 角色 × 各自的判断立场）", st["h"]))
    story.append(table(dossier["roles"], [26 * mm, 30 * mm, 18 * mm, 96 * mm],
                       head=["角色", "立场", "置信", "判断依据"]))

    story.append(Paragraph("三、规则依据（逐条可解释：条款 / 后果 / 整改）", st["h"]))
    if dossier["rule_rows"]:
        story.append(table(dossier["rule_rows"],
                           [16 * mm, 26 * mm, 13 * mm, 34 * mm, 28 * mm, 25 * mm, 28 * mm],
                           head=["编号", "条款", "级别", "提示", "制度依据", "后果", "整改要求"]))
    else:
        story.append(Paragraph("本次复核未命中任何业务规则。", st["p"]))

    story.append(Paragraph("四、科目建议（Top-5，含依据）", st["h"]))
    if dossier["subj_rows"]:
        story.append(table(dossier["subj_rows"], [40 * mm, 20 * mm, 110 * mm],
                           head=["建议科目", "评分", "依据"]))
    else:
        story.append(Paragraph("（未产生科目建议）", st["p"]))

    story.append(Paragraph("五、成本留痕（分级调用的实际开销）", st["h"]))
    story.append(table(dossier["cost_rows"], [45 * mm, 125 * mm]))

    if dossier["appr_rows"]:
        story.append(Paragraph("六、审批流转记录", st["h"]))
        story.append(table(dossier["appr_rows"],
                           [30 * mm, 22 * mm, 26 * mm, 32 * mm, 60 * mm],
                           head=["环节", "状态", "审批人", "时间", "意见"]))

    story.append(Paragraph("七、防篡改封存信息（哈希链）", st["h"]))
    story.append(table(dossier["chain_rows"], [45 * mm, 125 * mm]))
    story.append(Spacer(1, 4))
    story.append(Paragraph(
        "上述哈希由本条记录的内容、前序哈希与时间戳共同计算，任一字段被修改都会导致校验失败；"
        "验证方式：系统状态页「校验哈希链」或调用 /api/v1/audit/verify。", st["small"]))
    story.append(Spacer(1, 10))
    story.append(Paragraph(
        "电子签名栏（归档时由责任人手签）：", st["p"]))
    story.append(table([["会计复核人", "__________", "日期", "__________"],
                        ["财务主管", "__________", "日期", "__________"],
                        ["归档编号", "__________", "保管期限", "30 年"]],
                       [32 * mm, 58 * mm, 32 * mm, 48 * mm]))
    story.append(Spacer(1, 8))
    story.append(Paragraph("生成时间：%s　｜　系统：VoucherTutor v3（华为云 AgentArts 多智能体编排）　｜　"
                           "本记录不可篡改" % dossier["generated_at"], st["small"]))
    doc.build(story)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# HTML 降级版（环境无 reportlab 时；浏览器打印即可得 PDF）
# ---------------------------------------------------------------------------
def render_html(dossier):
    def rows(rs):
        return "".join(
            "<tr>" + "".join("<td>%s</td>" % _esc(c) for c in r) + "</tr>" for r in rs)

    tpl = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>%(title)s</title>
<style>
 body{font-family:"Microsoft YaHei",system-ui;max-width:900px;margin:24px auto;color:#1b2733}
 h1{font-size:20px;text-align:center} h2{font-size:14px;color:#0b3d91;margin-top:18px}
 table{border-collapse:collapse;width:100%%;font-size:12px;margin-top:6px}
 th,td{border:1px solid #9aa5b1;padding:6px;text-align:left;vertical-align:top}
 th{background:#e8eff9} .note{font-size:11px;color:#56637a}
 @media print{button{display:none}}
</style></head><body>
<button onclick="window.print()" style="padding:8px 16px">打印 / 另存为 PDF</button>
<h1>%(title)s</h1>
<p class="note">本底稿依据《会计档案管理办法》生成，含决策依据、证据链与防篡改封存信息。</p>
<h2>一、复核对象与结论</h2>
<table><tr><th>项目</th><th>内容</th></tr>%(overview)s</table>
<p class="note">安全门扫描：%(sec)s</p>
<h2>二、多智能体复核链路</h2>
<table><tr><th>角色</th><th>立场</th><th>置信</th><th>判断依据</th></tr>%(roles)s</table>
<h2>三、规则依据</h2>
<table><tr><th>编号</th><th>条款</th><th>级别</th><th>提示</th><th>制度依据</th><th>后果</th><th>整改要求</th></tr>%(rules)s</table>
<h2>四、科目建议</h2>
<table><tr><th>建议科目</th><th>评分</th><th>依据</th></tr>%(subj)s</table>
<h2>五、成本留痕</h2>
<table><tr><th>项目</th><th>值</th></tr>%(cost)s</table>
<h2>六、防篡改封存信息</h2>
<table><tr><th>项目</th><th>值</th></tr>%(chain)s</table>
<p class="note">生成时间：%(gen)s　｜　系统：VoucherTutor v3（华为云 AgentArts 多智能体编排）</p>
</body></html>"""
    sec = dossier["security"]
    return tpl % {
        "title": _esc(dossier["title"]),
        "overview": rows(dossier["overview"]),
        "sec": _esc(("已拦截：" + "、".join(sec["vectors"])) if sec["blocked"] else "通过（无恶意向量）"),
        "roles": rows(dossier["roles"]),
        "rules": rows(dossier["rule_rows"]),
        "subj": rows(dossier["subj_rows"]),
        "cost": rows(dossier["cost_rows"]),
        "chain": rows(dossier["chain_rows"]),
        "gen": _esc(dossier["generated_at"]),
    }


def export(session_id, result, audit_node=None, approval=None, tenant=""):
    """导出底稿：优先 PDF，缺依赖时降级为可打印 HTML。

    返回 (bytes, content_type, filename, degrade)
    """
    d = build_dossier(session_id, result, audit_node, approval, tenant)
    fname = "审计底稿_%s_%s" % (session_id or "unknown",
                               time.strftime("%Y%m%d%H%M%S"))
    if PDF_OK:
        try:
            return render_pdf(d), "application/pdf", fname + ".pdf", False
        except Exception as e:      # 渲染失败也要给会计一份能用的底稿
            print("[auditpdf] PDF 渲染失败，降级 HTML：%s" % str(e)[:120])
    return (render_html(d).encode("utf-8"), "text/html; charset=utf-8",
            fname + ".html", True)
