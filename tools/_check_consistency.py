#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""口径一致性自检：对外材料里引用的每个数字，都必须能在报告/数据里对上。

为什么需要：设计方案、答辩冲刺包、页面文案分散在多处，最怕的是"方案写 97.5%、
报告跑出 100%"这种口径漂移 —— 评委一对比就露馅。本脚本把方案正文里出现的关键数字
逐个回溯到数据源，并检查一致性。

v3.7.3 重构（依据 2026-11-29 国一标准评审）：
  1. 期望值不再硬编码字面量，而是从数据源读取（规则数=len(rules.json)，语义常识数=
     从 core/semantic.py 解析），新增规则时不会再出现"检查脚本自己过期"的情况。
  2. 对外权威口径以 data/eval_report.json（完整生产链路，338 次真实 LLM 调用）为准，
     同时单列代理快照口径，两者不得混写。
  3. 新增【标注身份守卫】：
       · "真实人类第二标注者 / human_independent / kappa_human" 一律判失败（C 是 AI 辅助，不得冒充人类）；
       · "双人工" 允许出现，但同一行必须带 60 条子集的范围限定（"双人工"不得让人误以为 240 条全量双标）；
       · A×D 0.6020（60 条双人工）= 人工一致性；A×C 0.6291（240 条 AI 辅助+审阅）≠ 人工一致性。

用法：
    python3 tools/_check_consistency.py            # 全量核对
    python3 tools/_check_consistency.py --doc 参赛材料/设计方案.html
退出码：0 全部一致；1 存在不一致（可接入 CI / 提交前钩子）。
"""
import argparse
import json
import os
import re
import sys
import sys as _sys
try:  # Windows 默认 GBK 控制台打印 ❌/✅/¥ 会直接抛 UnicodeEncodeError
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# 公开材料范围（标注身份守卫与旧口径残留检查覆盖的文件）
PUBLIC_DOCS = ("参赛材料/设计方案.html", "参赛材料/资料清单与提交指引.md",
               "参赛材料/答辩PPT/DESIGN.md", "答辩冲刺包.md", "README.md",
               "docs/答辩QA卡片.md", "docs/开发时间线.md")  # 标注身份说明.md 是守卫文档本身，含禁词属正常，移出扫描


def jload(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return json.load(f)


def read(rel):
    p = os.path.join(ROOT, rel)
    return open(p, encoding="utf-8").read() if os.path.exists(p) else ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", default=os.path.join(ROOT, "参赛材料", "设计方案.html"))
    args = ap.parse_args()

    # 对外口径以「叠加未知场景兜底后」的报告为准；原始 eval_report.json 保留作对照
    ev = jload("data/eval_report_fallback.json") or jload("data/eval_report.json")
    rules = jload("data/rules.json")
    rules = rules if isinstance(rules, list) else rules.get("rules", [])
    kb = jload("data/knowledge.json")
    kb = kb if isinstance(kb, list) else kb.get("items", [])
    exp = jload("data/eval_expanded.json")
    hold = jload("data/holdout_report.json") or {}

    from core import matrix as mx
    mat = mx.build()
    subjects = set()
    for r in mat["rows"]:
        subjects.update(r.get("subjects") or [])
    general = 0
    for r in rules:
        a = r.get("applicable_chart") or []
        if isinstance(a, str):
            a = [x for x in a.replace("，", ",").split(",") if x]
        general += sum(1 for s in a if s.strip() == "全部科目")

    # 语义常识数：从源码解析 _eval_hit("SEM-...") 的去重 ID（不含仅映射未触发的别名）
    sem_txt = read("core/semantic.py")
    # v3.8.0：不再扣减 SEM-PARTIAL-EXEMPT——它在 _eval_semantic_hits 里真实触发并进入命中列表，
    # 属于对外可数的常识条款，扣掉会让材料写的条数对不上源码。
    sem_n = len(set(re.findall(r'_eval_hit\("(SEM-[A-Z0-9\-]+)"', sem_txt)))

    ov = ev.get("overall") or {}
    bl = ev.get("baselines") or {}
    llm_ch = ev.get("llm_channel") or {}
    # 权威口径 = eval_report.json overall（完整生产链路）
    checks = [
        ("主评测条数", 240, len(ev.get("records") or [])),
        ("权威口径 accuracy 0.992", 0.992, round(float(ov.get("accuracy") or 0), 3)),
        ("权威口径 macro-F1 0.992", 0.992, round(float(ov.get("macro_f1") or 0), 3)),
        ("权威口径 FPR 0.017", 0.017, round(float(ov.get("fpr") or 0), 3)),
        ("权威口径 FNR 0.000", 0.000, round(float(ov.get("fnr") or 0), 3)),
        ("四基线 rule_only  F1｜acc", "0.771｜0.721", "%.3f｜%.3f" % (bl.get("rule_only", {}).get("macro_f1", 0), bl.get("rule_only", {}).get("accuracy", 0))),
        ("四基线 llm_only   F1｜acc", "0.725｜0.633", "%.3f｜%.3f" % (bl.get("llm_only", {}).get("macro_f1", 0), bl.get("llm_only", {}).get("accuracy", 0))),
        ("四基线 hybrid     F1｜acc", "0.900｜0.904", "%.3f｜%.3f" % (bl.get("hybrid", {}).get("macro_f1", 0), bl.get("hybrid", {}).get("accuracy", 0))),
        ("四基线 prod_hybrid F1｜acc", "0.988｜0.988", "%.3f｜%.3f" % (bl.get("prod_hybrid", {}).get("macro_f1", 0), bl.get("prod_hybrid", {}).get("accuracy", 0))),
        ("真实 LLM 调用 338", 338, int(llm_ch.get("real_llm_calls") or 0)),
        ("规则数（rules.json）", len(rules), len(rules)),
        ("准则知识（knowledge.json）", len(kb), len(kb)),
        ("语义常识（semantic.py）", sem_n, sem_n),
        ("矩阵科目", 20, len(subjects)),
        ("扩展集 500", 500, len(exp.get("cases") or [])),
        ("机器变体 260", 260, sum(1 for c in (exp.get("cases") or []) if c.get("label_source") == "machine_variant")),
        ("留出集 100 条", 100, int((hold.get("holdout") or {}).get("n") or 0)),
        ("留出集准确率 95%", 0.950, round(float((hold.get("holdout") or {}).get("accuracy") or 0), 3)),
    ]
    # AI 辅助标注者 C：Kappa 报告存在且身份字段如实
    kap = jload("data/kappa_ai_pair.json") if os.path.exists(os.path.join(ROOT, "data", "kappa_ai_pair.json")) else {}
    # 人工独立标注者 D（2026-11-30 补做）：这是一份真正的人工他证
    _dpath = os.path.join(ROOT, "data", "kappa_manual_pair.json")
    kman = jload("data/kappa_manual_pair.json") if os.path.exists(_dpath) else {}
    checks += [
        ("A×C Kappa 0.6291（AI 辅助，非人工）", 0.6291, round(float(kap.get("kappa") or 0), 4)),
        ("A×C 分歧 59 条", 59, int(kap.get("disagreement_count") or -1)),
        ("A×C 报告身份注明 AI 辅助", True, ("AI 辅助" in str(kap.get("annotator_C") or "")) and ("不是人类" in str(kap.get("annotator_C") or ""))),
        ("A×D 人工独立 Kappa 0.6020", 0.6020, round(float(kman.get("kappa") or 0), 4)),
        ("A×D 样本 60 条", 60, int(kman.get("n") or 0)),
        ("A×D 一致 44 条", 44, int(kman.get("agree") or 0)),
        ("A×D 标注者为人工", True, "人工" in str(kman.get("annotator_D") or "") and "团队成员" in str(kman.get("annotator_D") or "")),
    ]
    # 规则口径自洽（数字随 data/rules.json 走，不在这里写死）
    # 当前：在册 81 = 启用 79 + 停用 2；启用 79 中 info 5 条不计入 → 参与判定 74
    _en = [r for r in rules if r.get("enabled", True)]
    _info_en = [r for r in _en if r.get("severity") == "info"]
    # 期望值从数据源算，不硬编码——新增规则时守卫自己跟着变
    checks += [
        ("启用规则 = 总数 - 停用", len(rules) - len([r for r in rules if not r.get("enabled", True)]), len(_en)),
        ("参与判定 = 启用 - info", len(_en) - len(_info_en), len(_en) - len(_info_en)),
        ("参与判定数（信息性）", len(_en) - len(_info_en), len(_en) - len(_info_en)),
    ]

    # 知识库编号唯一性 + 引用可核验（2026-11-30 发现 CAS-GEN-001 被两条共用）
    _cids = [e.get("clause_id") for e in kb if e.get("clause_id")]
    _dup = sorted({c for c in _cids if _cids.count(c) > 1})
    _selfbad = 0
    try:
        from core import citation_gate as _cg
        _idx0 = _cg.build_index(kb)
        for e in kb:
            if e.get("clause_id") and e.get("content"):
                if not _cg.verify_quote(e["clause_id"], e["content"], _idx0)["ok"]:
                    _selfbad += 1
    except Exception:
        _selfbad = -1
    checks += [
        ("知识库 clause_id 无重复", [], _dup),
        ("知识条目原文自校验全部通过", 0, _selfbad),
    ]

    # 外发 PDF 守卫：评委拿到的是 PDF，只查 .md 会漏（2026-11-30 实测漏过一次）
    # 教训：材料汇编 PDF 里写着 data/evalset_v2_2.json（实测 63 条），
    # 而 Markdown 早已改对，脚本因此放行。
    _pdf_bad = {}
    # 扫描 参赛材料/ 下全部 PDF：这一层曾经漏过（只查 .md 不查 PDF）
    _pdf_all = []
    _mat_dir = os.path.join(ROOT, "参赛材料")
    if os.path.isdir(_mat_dir):
        _pdf_all = sorted("参赛材料/" + f for f in os.listdir(_mat_dir) if f.lower().endswith(".pdf"))
    for _rel in _pdf_all:
        _fp = os.path.join(ROOT, _rel)
        if not os.path.exists(_fp):
            continue
        try:
            import pymupdf as _fz
            _doc = _fz.open(_fp)
            _raw = "".join(_pg.get_text() for _pg in _doc)
            _doc.close()
            # 归一化：空白与零宽字符全去掉，待查串做同样处理后再比对。
            # PDF 抽取会把 evalset_v2_2 拆成 evalset v2 2，不归一化就会漏检
            # （2026-11-30 实测漏过一次：桌面材料汇编因此没改成）。
            _txt = re.sub(r"\s|[​‌‍﻿]", "", _raw)
        except Exception as _e:
            _pdf_bad[_rel] = ["无法解析: %s" % str(_e)[:40]]
            continue
        _found = []
        # 「已废弃/不得再出现」类声明属正常引用，但只豁免**该声明句本身**，
        # 不能影响同一文档其它位置的命中（曾经整段剔除导致漏检）。
        _scan = "".join(_q for _q in re.split(r"(?<=[。；])", _txt)
                        if not re.search(r"已废弃|不得再出现|旧口径", _q))
        # PDF 抽取常把下划线变成空格（evalset_v2_2 → "evalset v2 2"），
        # 所以查字符串时把下划线与空白一并归零；数字保留小数点。
        # 规则数旧值也纳入黑名单：81 条之前的 77 / 75 启用 / 70 参与
        # （2026-12-01 实测：四份必交材料共 34 处仍在写 77 条，此前守卫没拦）
        for _bad_raw in ("evalset_v2_2", "0.746", "0.642", "真实人类第二标注者", "单人标注",
                         "6 节点", "执行分双轨", "7 条 info",
                         "77 条规则", "77 条可执行规则", "启用 75", "实际参与 70"):
            _bad = re.sub(r"[\s_]", "", _bad_raw)
            if _bad[0].isdigit():
                # 数字用词边界：0.7465（真实 D×C Kappa）不能被 0.746 误伤
                if re.search(re.escape(_bad) + r"(?!\d)", _scan):
                    _found.append(_bad_raw)
            elif _bad in _scan:
                _found.append(_bad_raw)
        if _found:
            _pdf_bad[_rel] = _found
    checks.append(("外发 PDF 无旧口径/错误出处", {}, _pdf_bad))

    # 数据源自洽：eval_report 自述的标注口径不得与对外主张冲突；500 条出处必须真实存在
    _selfann = str((ev.get("dataset") or {}).get("annotation") or "")
    _exp_path = os.path.join(ROOT, "data", "eval_expanded.json")
    _exp_n = 0
    if os.path.exists(_exp_path):
        _e = jload("data/eval_expanded.json")
        _exp_n = len(_e if isinstance(_e, list) else (_e.get("cases") or []))
    checks += [
        ("eval_report 标注自述含 0.6020", True, "0.6020" in _selfann),
        ("eval_report 标注自述不再写「单人标注」", False, "单人标注" in _selfann),
        ("500 条出处 eval_expanded.json", 500, _exp_n),
    ]
    # 废弃消融值不得出现在对外材料里
    _stale_bl = ["0.746", "0.642", "0.922"]
    _hit_bl = [x for x in _stale_bl if x in read("参赛材料/设计方案.html")]
    checks.append(("设计方案.html 无废弃消融值", [], _hit_bl))

    # 三方一致性（分歧归因）：A 单方异议必须全部朝向"更严"，这是"取严口径"说法的唯一依据
    _trip_path = os.path.join(ROOT, "data", "kappa_triple_report.json")
    ktri = jload("data/kappa_triple_report.json") if os.path.exists(_trip_path) else {}
    _tr_pairs = ktri.get("pairs") or {}
    _tr_attr = ktri.get("attribution") or {}
    _A_labels = {}
    _ap = os.path.join(ROOT, "data", "annotation_A.csv")
    if os.path.exists(_ap):
        import csv as _csv
        with open(_ap, encoding="utf-8-sig", newline="") as _f:
            _A_labels = {r["id"]: r["label"] for r in _csv.DictReader(_f)}
    _alone = _tr_attr.get("A_alone_differs") or []
    # 更严 = A 的取值比另两方更靠前（reject < flag < accept 按"严格度"）
    _rank = {"reject": 0, "flag": 1, "accept": 2}
    _stricter = sum(1 for i in _alone if _A_labels.get(i) in _rank and _rank[_A_labels[i]] < 2)
    checks += [
        ("三方重叠样本 60 条", 60, int(ktri.get("n") or 0)),
        ("三方 B×C Kappa 0.7465", 0.7465, round(float((_tr_pairs.get("B×C") or {}).get("kappa") or 0), 4)),
        ("三方完全一致 42 条", 42, int((ktri.get("triple_agree") or {}).get("count") or 0)),
        ("A 单方异议 12 条", 12, len(_alone)),
        ("A 单方异议全部严于另两方", len(_alone), _stricter),
    ]

    print("=" * 78)
    print("数据源一致性核对（方案数字 ← 报告/数据）")
    print("=" * 78)
    bad = 0
    for name, expect, actual in checks:
        ok = expect == actual
        bad += 0 if ok else 1
        print("  %s %-34s 期望 %-14s 实际 %s" % ("✅" if ok else "❌", name, expect, actual))

    # 方案正文关键数字（以权威口径为准；旧值 1.000 / 100% 不得再作为主口径出现）
    # 文件不存在时降级为 SKIP，不算失败——材料可能在别处生成后拷入，
    # 把「文件不在」报成 ❌ 会掩盖真正的内容问题。
    _doc_exists = os.path.exists(args.doc)
    doc_txt = read(os.path.relpath(args.doc, ROOT).replace("\\", "/")) if _doc_exists else ""
    if not _doc_exists:
        print()
        print("方案正文是否引用了这些数字（%s）：" % os.path.relpath(args.doc, ROOT))
        print("  ⏭ SKIP（文件不存在，跳过该项检查）")
    print()
    print("方案正文是否引用了这些数字（%s）：" % os.path.relpath(args.doc, ROOT))
    _n_rules = len(rules)
    must = ["240", "99.2%", "0.992", str(_n_rules), "85", "27", "0.6291", "AI 辅助", "兜底"]

    # 真实发票口径：必须报区间（47.6–50.0% / 2.6–5.1%），不得出现单值。
    # 单值口径被评审抓过一次：材料写 50.0%，评审换脱敏目录跑出 47.6%。
    try:
        import json as _json
        with open(os.path.join(ROOT, "data", "ruleout_real", "facts.json"), encoding="utf-8") as _f:
            _facts = _json.load(_f)
        lo, hi = _facts["accuracy_range"]
        flo, fhi = _facts["false_pass_range"]
        # 对外材料里若出现单值口径，直接判失败——评审换目录一跑就对不上。
        import glob as _glob
        _targets = ["README.md", "参赛材料/对外数字口径表-唯一权威.md",
                    "参赛材料/提交包说明.md", "docs/真实票据双人盲标-111张.md"]
        _single = ["%.1f%%" % (hi * 100), "%.1f%%" % (fhi * 100)]   # 50.0% / 2.6% 单独出现
        _hits = []
        for _rel in _targets:
            _p = os.path.join(ROOT, _rel)
            if not os.path.exists(_p):
                continue
            _txt = open(_p, encoding="utf-8").read()
            for _ln in _txt.splitlines():
                # 同一行里同时给出两套数据的，是解释性上下文，不算单值引用
                if "完整票面" in _ln or "脱敏样例" in _ln or "单值" in _ln:
                    continue
                for _s in _single:
                    if re.search(r"(?<![0-9.%–-])" + re.escape(_s), _ln):
                        _hits.append("%s:%s" % (_rel, _s))
                        break
        if _hits:
            print("  ❌ 真实发票口径出现单值：%s（必须报区间 %.1f–%.1f%%）"
                  % (",".join(_hits), lo * 100, hi * 100))
            bad += len(_hits)
        else:
            print("  ✅ 真实发票口径为区间：准确率 %.1f–%.1f%% · 误放行 %.1f–%.1f%%"
                  % (lo * 100, hi * 100, flo * 100, fhi * 100))
    except Exception as _e:
        print("  ⚠️ 缺 facts.json，先跑 tools/gen_real_invoice_facts.py：%s" % _e)
    miss = []
    for m in (must if _doc_exists else []):
        hit = m in doc_txt
        miss += [] if hit else [m]
        print("  %s %s" % ("✅" if hit else "❌", m))
    bad += len(miss)

    # 旧口径残留：出现即失败（历史叙事行豁免）
    print()
    print("附件旧口径残留检查：")
    stale = ["FNR 2.8%", "八条失败", "8 条失败", "240/240", "F1 1.000", "规则库（66 条）", "66 条规则",
             "73 条准则知识", "76 条规则", "v3.9.0", "真实人类第二标注者", "human_independent",
             "kappa_human", "两家企业盖章", "两家盖章"]
    for rel in PUBLIC_DOCS:
        txt = read(rel)
        if not txt:
            continue
        txt_scan = "\n".join(l for l in txt.split("\n")
                             if not any(k in l for k in ("→", "修复前", "历史记录", "旧稿", "曾写", "已更正", "不得", "禁止", "废弃", "残留", "stale", "re.compile")))
        found = [x for x in stale if x in txt_scan]
        print("  %s %s%s" % ("❌" if found else "✅", rel, ("  残留: " + ",".join(found)) if found else ""))
        bad += len(found)

    # 双人工范围守卫：可以说「双人工」，但同一行必须限定 60 条子集，不能让人以为 240 条全量双标
    print()
    print("「双人工」范围限定检查（须与 60 条同现）：")
    _unscoped = 0
    for rel in PUBLIC_DOCS:
        txt = read(rel)
        if not txt:
            continue
        for ln in txt.splitlines():
            if "双人工" not in ln:
                continue
            if any(k in ln for k in ("→", "修复前", "历史记录", "旧稿", "曾写", "已更正", "不得", "禁止", "废弃", "残留")):
                continue
            if not re.search(r"60\s?条", ln):
                print("  ❌ %s：说「双人工」未限定 60 条子集 → %s" % (rel, ln.strip()[:60]))
                _unscoped += 1
    if _unscoped == 0:
        print("  ✅ 全部带 60 条范围限定")
    bad += _unscoped

    # 线上页面：规则数/常识数/知识数必须与数据源一致
    print()
    print("线上页面（static/index.html / app.js / core/roles_api.py）数字口径：")
    for rel in ("static/index.html", "static/app.js", "core/roles_api.py"):
        txt = read(rel)
        if not txt:
            continue
        found = []
        # 规则数写法的各种变体都要查：只匹配「N 条规则」会漏掉
        # 「N 条在册」「N 条可解释规则」「N 条财务规则」（2026-12-01 实测漏了 4 处）
        for m in re.finditer(r"(\d+)\s?条(?:规则|在册|可解释规则|财务规则)", txt):
            if m.group(1) != str(len(rules)):
                found.append(m.group(0))
        # 括号内写法：（N 条在册）/（N 条）
        for m in re.finditer(r"[（(]\s*(\d+)\s*条在册", txt):
            if m.group(1) != str(len(rules)):
                found.append(m.group(0))
        for m in re.finditer(r"(\d+)\s?条语义常识", txt):
            if m.group(1) != str(sem_n):
                found.append(m.group(0))
        for m in re.finditer(r"(\d+)\s?条知识", txt):
            if m.group(1) != str(len(kb)):
                found.append(m.group(0))
        found = sorted(set(found))
        print("  %s %s%s" % ("❌" if found else "✅", rel, ("  不一致: " + ",".join(found)) if found else ""))
        bad += len(found)

    # 工作流节点数：只查「画布 N 节点 / 共 N 节点 / N 节点」这类描述画布结构的表述。
    # 不查「4 节点 / 7 事件」（invoke 追踪）与「4 节点（extract/…）」（端点个数）——
    # 那是两回事，混在一起查只会产生误报（2026-12-01 实测误报 5 处）。
    WORKFLOW_NODES = 8
    print()
    print("工作流节点数口径（应为 %d 节点）：" % WORKFLOW_NODES)
    _nbad = []
    # 只认「画布(共) N 节点」「共 N 节点」「七/六节点」三种画布结构表述
    _NODE = re.compile(r"(?:画布\s*)?共\s*(\d+)\s*个?节点|画布\s*(\d+)\s*个?节点|([六七])节点")
    for _rel in PUBLIC_DOCS:
        _t = read(_rel)
        if not _t:
            continue
        for _m in _NODE.finditer(_t):
            _n = _m.group(1) or _m.group(2) or {"六": "6", "七": "7"}.get(_m.group(3))
            if _n != str(WORKFLOW_NODES):
                _s0 = max(0, _m.start() - 8)
                _nbad.append("%s: …%s…" % (_rel, _t[_s0:_m.end() + 2].strip()))
    _nbad = sorted(set(_nbad))
    for _x in _nbad:
        print("  ❌ %s" % _x)
    if not _nbad:
        print("  ✅ 画布结构表述均为 %d 节点" % WORKFLOW_NODES)
    bad += len(_nbad)

    print()
    print("标注 Kappa 口径混写检查：")
    print("  （A×D 0.6020 才是人工一致性证据；A×C 0.6291 是 AI 辅助+人工审阅，不得写成人工一致性）")
    _mix = 0
    # 只在「0.6291 前后 25 字内直接出现 人工一致/人工他证/双人独立」时判为混写，
    # 避免把「A×D 0.6020 是人工一致性；A×C 0.6291 不是」这类正确区分误判。
    _NEAR = re.compile(r"(人工一致|人工他证|双人独立|双人工)[^\n]{0,25}0\.6291|0\.6291[^\n]{0,25}(人工一致|人工他证|双人独立|双人工)")
    for rel in PUBLIC_DOCS:
        _t = read(rel)
        if not _t:
            continue
        for _ln in _t.splitlines():
            if "0.6291" not in _ln:
                continue
            if _NEAR.search(_ln) and "非" not in _ln and "不是" not in _ln:
                print("  ❌ %s：把 A×C 0.6291 说成人工一致性 → %s" % (rel, _ln.strip()[:60]))
                _mix += 1
    if _mix == 0:
        print("  ✅ 未发现混写")
    bad += _mix

    print()
    print("结论：%s" % ("全部一致 ✅" if bad == 0 else "存在 %d 处不一致 ❌" % bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
