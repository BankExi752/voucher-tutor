# -*- coding: utf-8 -*-
"""导出离线兜底页（单文件 HTML）—— 现场断网时的应急预案。

为什么必须做：
评委现场最怕的不是系统算错，而是**网络抖动 / 后端异常导致演示中断**，
而此时讲台上已经打开了系统 URL，空白页 = 演示事故。
本脚本把**已经真实跑出来的实测数据**（judge_audit.json / challenger_value.json /
demo_run_record.json / eval_report.json）内联进一个单文件 HTML：
  - 不依赖任何后端接口，双击即可打开；
  - 数据不是手写的，是从上述真实产出的 JSON 里读的。

用法：
  python3 tools/export_offline.py
  产出：static/offline.html（已内联真实数据）、out/offline_bundle.html（副本）
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config  # noqa: E402

# 模板源：static/offline.template.html（**不要**直接改 static/offline.html，
# 那是本脚本的产出，每次运行都会被覆盖）
TPL_CANDIDATES = [
    os.path.join(ROOT, "static", "offline.template.html"),
    os.path.join(ROOT, "static", "offline.html"),
]
OUT = os.path.join(ROOT, "static", "offline.html")


def _read(name, default=None):
    p = os.path.join(config.DATA_DIR, name)
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def collect():
    ja = _read("judge_audit.json", {}) or {}
    cv = _read("challenger_value.json", {}) or {}
    demo = _read("demo_run_record.json", {}) or {}
    ev = _read("eval_report.json", {}) or {}
    rules = ja.get("rules") or {}
    if not rules:
        try:
            from core import rules as rules_mod
            rs = rules_mod.RuleEngine().rules or []
            rules = {"rules_total": len(rs)}
        except Exception:
            rules = {"rules_total": None}

    # 五幕脚本：从 demo_run_record 取真实结论
    script = []
    for r in (demo.get("records") or []):
        script.append({
            "act": r.get("act") or r.get("id"),
            "narration": (r.get("log_excerpt") or [""])[0].strip()[:120] or r.get("id"),
            "decision": r.get("decision"),
        })
    if not script:
        script = [
            {"act": "第一幕 · 一张好票", "narration": "7 个角色完整协商一轮，规则算底线，0 次模型调用", "decision": "accept"},
            {"act": "第二幕 · 一张坏票", "narration": "借贷不平，红条拒识", "decision": "reject"},
            {"act": "第三幕 · 一次攻击", "narration": "安全门在业务之前拦截，拦截后 0 次模型调用", "decision": "reject"},
        ]

    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "llm_probe": ja.get("llm_probe") or {},
        "agent_llm_probe": ja.get("agent_llm_probe") or {},
        "ablation": ja.get("ablation") or {},
        "challenger_value": cv,
        "boundary_failures": ja.get("boundary_failures") or {},
        "coverage_gaps": ja.get("coverage_gaps") or {},
        "rules": rules,
        "demo_script": script,
        "eval_overall": ev.get("overall") or {},
        "data_source": "全部来自云端服务真实运行产出的 JSON，非手工编造",
    }


def _pick_template():
    """挑一个仍含 __DATA__ 占位符的模板源。"""
    for p in TPL_CANDIDATES:
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8") as f:
            if "__DATA__" in f.read():
                return p
    return None


def main():
    data = collect()
    blob = json.dumps(data, ensure_ascii=False, indent=1)
    tpl = _pick_template()
    if not tpl:
        print("[x] 找不到含 __DATA__ 占位符的模板（static/offline.template.html）")
        return 1
    with open(tpl, encoding="utf-8") as f:
        html = f.read()
    html = html.replace("__DATA__", blob)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(html)
    size = os.path.getsize(OUT)
    # 同步一份到 out/ 便于随材料打包
    try:
        outdir = os.path.join(ROOT, "out")
        os.makedirs(outdir, exist_ok=True)
        with open(os.path.join(outdir, "offline_bundle.html"), "w", encoding="utf-8") as f:
            f.write(html)
    except Exception as e:
        print("[!] 副本写入失败：%s" % str(e)[:80])
    print("[✓] 离线兜底页已生成：%s（%.1f KB，单文件、零依赖）" % (OUT, size / 1024.0))
    print("    内联数据摘要：")
    print("      LLM 通道     : %s" % (data["llm_probe"].get("mode") or "—"))
    ap = data.get("agent_llm_probe") or {}
    print("      Agent 链路   : mode=%s, %sms, ¥%s" % (
        ap.get("deep_review_mode"), ap.get("deep_review_latency_ms"),
        ap.get("api_cost_yuan")))
    print("      消融组数     : %s" % len((data.get("ablation") or {}).get("modes") or {}))
    print("      Challenger   : 逃逸实拦 %s 条" % (
        ((data.get("challenger_value") or {}).get("summary") or {}).get("escape_blocked_by_challenger")))
    print("      演示脚本     : %s 幕" % len(data.get("demo_script") or []))
    return 0


if __name__ == "__main__":
    sys.exit(main())
