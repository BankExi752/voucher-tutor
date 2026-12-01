#!/usr/bin/env python3
"""多模型同口径 A/B —— 让"模型可替换"不只是一句口号，而是一张可复现的对比表。

回应评委的问题："为什么用 DeepSeek 不用盘古？换个模型同口径跑一遍是多少？"

做法：
  1. 从 data/models.json 读取通道配置（base_url / model / env）；
  2. 每个通道用**独立子进程**跑同一批样例、同一引擎、同一记忆种子
     （子进程隔离是为了避免模块级 config 缓存串味 —— 这是实测踩过的坑）；
  3. 汇总成一张表：Top-1 命中、LLM 引入的错误（幻觉）、LLM 修正的错误、
     调用次数、成本、耗时；
  4. 通道密钥缺失时**如实标注"未执行"**，绝不伪造数据。

用法：
    python3 tools/_multi_model_ab.py --models deepseek,doubao
    python3 tools/_multi_model_ab.py --models deepseek --cases subject,probe
输出：data/multi_model_ab_report.json
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import sys as _sys
try:  # Windows 默认 GBK 控制台打印 ❌/✅/¥ 会直接抛 UnicodeEncodeError
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

MODELS = os.path.join(ROOT, "data", "models.json")
OUT = os.path.join(ROOT, "data", "multi_model_ab_report.json")


def load_models():
    with open(MODELS, encoding="utf-8") as f:
        return json.load(f)


def resolve_env(spec):
    """把 ${NAME} 占位符解析成真实环境变量；缺失则返回 None（该通道未执行）。"""
    env = dict(os.environ)
    missing = []
    out = {}
    for k, v in (spec or {}).items():
        if isinstance(v, str) and v.startswith("${") and v.endswith("}"):
            name = v[2:-1]
            real = os.environ.get(name, "")
            if not real:
                missing.append(name)
            out[k] = real
        else:
            out[k] = v
    return out, missing


def run_channel(ch, cases, timeout=900):
    """用独立子进程跑一个通道的两个科目集。"""
    env_base = dict(os.environ)
    env_extra, missing = resolve_env(ch.get("env"))
    if missing:
        return {"channel": ch["id"], "status": "skipped",
                "reason": "缺少密钥环境变量：%s" % ", ".join(missing),
                "metrics": {}}

    results = {}
    for case_key in cases:
        script = os.path.join(ROOT, "tools", "_llm_subject_ab.py")
        cmd = [sys.executable, script]
        if case_key == "probe":
            cmd.append("--probe")
        env = dict(env_base)
        env.update(env_extra)
        t0 = time.time()
        try:
            p = subprocess.run(cmd, cwd=ROOT, env=env, timeout=timeout,
                               capture_output=True, text=True)
            out = p.stdout or ""
            results[case_key] = {
                "returncode": p.returncode,
                "stdout_tail": out.strip().splitlines()[-12:],
                "stderr_tail": (p.stderr or "").strip().splitlines()[-6:],
                "elapsed_sec": round(time.time() - t0, 1),
            }
        except subprocess.TimeoutExpired:
            results[case_key] = {"returncode": -9, "stdout_tail": [],
                                 "stderr_tail": ["timeout"], "elapsed_sec": timeout}
    return {"channel": ch["id"], "status": "executed",
            "env": {k: ("***" if "KEY" in k else v) for k, v in env_extra.items()},
            "metrics": results}


def parse_metrics(block):
    """从子进程输出里抽出指标行（保持与人工阅读一致的文本，便于贴进材料）。"""
    lines = []
    for l in (block or {}).get("stdout_tail") or []:
        t = l.strip()
        if any(k in t for k in ("决策树单独", "真实 LLM 通道", "LLM 引入", "Top-1 命中")):
            lines.append(t)
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="deepseek",
                    help="逗号分隔的通道 id（见 data/models.json）")
    ap.add_argument("--cases", default="subject,probe")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()

    cfg = load_models()
    chans = {c["id"]: c for c in cfg["channels"]}
    want = [x.strip() for x in args.models.split(",") if x.strip()]
    cases = [x.strip() for x in args.cases.split(",") if x.strip()]
    unknown = [x for x in want if x not in chans]
    if unknown:
        print("未知通道 id：%s（可用：%s）" % (", ".join(unknown), ", ".join(chans)))
        return 1

    print("=" * 74)
    print("多模型同口径 A/B  |  通道：%s  |  样例集：%s" % (", ".join(want), ", ".join(cases)))
    print("=" * 74)

    rows = []
    for cid in want:
        ch = chans[cid]
        print("\n▶ 通道 %s（%s）…" % (cid, ch.get("name")))
        r = run_channel(ch, cases)
        rows.append({"id": cid, "name": ch.get("name"), "vendor": ch.get("vendor"),
                     "status": r["status"], "note": ch.get("note"),
                     "reason": r.get("reason"),
                     "env": r.get("env"),
                     "cases": {k: {"summary": parse_metrics(v),
                                   "elapsed_sec": v.get("elapsed_sec"),
                                   "stderr_tail": v.get("stderr_tail")}
                               for k, v in (r.get("metrics") or {}).items()}})
        if r["status"] == "skipped":
            print("   ⚠️ 未执行：%s" % r.get("reason"))
        else:
            for k, v in (r.get("metrics") or {}).items():
                print("   [%s] %ds" % (k, v.get("elapsed_sec") or 0))
                for line in parse_metrics(v):
                    print("      " + line)

    executed = [r for r in rows if r["status"] == "executed"]
    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "protocol": "同批样例 · 同引擎 · 同记忆种子 · 逐通道独立子进程隔离配置",
        "cases": cfg.get("cases"),
        "channels": rows,
        "executed_count": len(executed),
        "skipped_count": len(rows) - len(executed),
        "conclusion": (
            "通道 %d 个已实测、%d 个待配置密钥/平台侧接入。"
            "每个已实测通道的 Top-1 命中、幻觉数、成本与耗时均随报告落盘，"
            "可当场复现；未执行的通道标注为「未执行」，不以任何方式估算或伪造。"
            % (len(executed), len(rows) - len(executed))
        ),
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print("\n报告已写入 %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
