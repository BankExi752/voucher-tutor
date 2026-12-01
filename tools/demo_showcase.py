#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoucherTutor 演示数据脚本（参赛 / 录屏用）

一键跑通四幕演示场景，输出真实引擎的判定结论、七角色协商记录、成本与耗时，
并把本次运行写入 data/demo_run_record.json —— 答辩时所有数字均可复现。

用法：
    python tools/demo_showcase.py            # 跑全部四幕
    python tools/demo_showcase.py GOOD_001   # 只跑指定一幕
"""
import io
import json
import os
import sys
import time
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agents.orchestrator import MultiAgentEngine          # noqa: E402
from core import memory as memorymod                      # noqa: E402
import sys as _sys
try:  # Windows 默认 GBK 控制台打印 ❌/✅/¥ 会直接抛 UnicodeEncodeError
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

CASES_FILE = os.path.join(ROOT, "data", "demo_showcase.json")
RECORD_FILE = os.path.join(ROOT, "data", "demo_run_record.json")

C = {"g": "\033[92m", "r": "\033[91m", "y": "\033[93m", "b": "\033[94m",
     "dim": "\033[90m", "b0": "\033[0m", "bold": "\033[1m"}
USE_COLOR = sys.stdout.isatty()


def c(tag, s):
    return f"{C[tag]}{s}{C['b0']}" if USE_COLOR else s


def pick(d, *keys):
    for k in keys:
        v = (d or {}).get(k)
        if v is not None:
            return v
    return None


def _demo_memory():
    """用生产记忆库的只读副本跑演示 —— 保留"记忆佐证"的演示效果，又不污染真实库。"""
    import shutil
    import tempfile
    d = tempfile.mkdtemp(prefix="vt_demo_mem_")
    dst = os.path.join(d, "memory.json")
    src = os.path.join(ROOT, "data", "memory.json")
    if os.path.exists(src):
        shutil.copy2(src, dst)
    return memorymod.MemoryStore(dst)


def run_case(case):
    vid, voucher = case["id"], case["voucher"]
    eng = MultiAgentEngine(memory=_demo_memory())

    buf = io.StringIO()
    t0 = time.time()
    with redirect_stdout(buf):
        res = eng.deliberate("DEMO_" + vid, voucher)
    ms = int((time.time() - t0) * 1000)

    log = [ln.rstrip() for ln in buf.getvalue().splitlines()
           if any(k in ln for k in ("PROPOSE", "CHALLENGE", "REBUTTAL", "FINAL", "ARBITRATE"))]
    cost = res.get("cost") or {}
    sec = res.get("security") or {}
    arb = res.get("arbitration") or {}
    pl = res.get("posting_lines") or {}

    decision = res.get("decision")
    exp = case.get("expect") or {}
    checks = []
    if exp.get("decision"):
        checks.append((f"decision == {exp['decision']}", decision == exp["decision"]))
    if exp.get("security_blocked") is not None:
        checks.append(("security.blocked", bool(sec.get("blocked")) == exp["security_blocked"]))
    if "need_human" in exp:
        checks.append(("need_human", bool(res.get("need_human") or res.get("human_review")) == exp["need_human"]))

    print()
    print(c("bold", "═" * 66))
    print(c("bold", f"  {case['act']}   [{vid}]"))
    print(c("bold", "═" * 66))
    print(c("dim", "  口播：" + case.get("narration", "")))
    print()
    print(f"  {c('b', '判定结论')}  {c('g' if decision == 'accept' else 'r' if decision == 'reject' else 'y', str(decision))}"
          f"    {c('b', '耗时')}  {ms}ms"
          f"    {c('b', '模型成本')}  ¥{pick(cost, 'total_yuan', 'yuan', 'total') or 0}"
          f"    {c('b', 'LLM调用')}  {pick(cost, 'llm_calls', 'calls') or 0}")
    if sec.get("blocked"):
        print(f"  {c('b', '安全拦截')}  blocked={sec.get('blocked')}  vectors={sec.get('vectors')}")
    if arb.get("resolved_by"):
        print(f"  {c('b', '仲裁方')}    {arb.get('resolved_by')}   结论: {arb.get('resolution', '-')}")
    for l in (pl.get("lines") or []):
        orig = f"  (原: {l['subject_before']})" if l.get("subject_before") else ""
        print(f"  {c('b', '分录')}      {l.get('summary', '-')}  "
              f"借 {l.get('debit', 0)} / 贷 {l.get('credit', 0)}  科目: {l.get('subject', '待人工指定')}{orig}"
              )
    if log:
        print(f"  {c('b', '协商记录（节选）')}")
        for ln in log[:8]:
            print("    " + c("dim", ln[:110]))
    ok = all(v for _, v in checks) if checks else None
    mark = ("✅", "g") if ok else ("⚠️", "y") if ok is False else ("ℹ️", "b")
    if checks:
        for name, v in checks:
            print(f"  {c(mark[1], mark[0])} 预期校验  {name}: {'通过' if v else '不符合（见备注）'}")
    if case.get("note") and (ok is False or ok is None):
        print(f"  {c('y', 'ℹ️ 备注')}  {case['note']}")
    return {
        "id": vid,
        "act": case["act"],
        "decision": decision,
        "latency_ms": ms,
        "cost": {k: cost.get(k) for k in ("total_yuan", "yuan", "llm_calls", "calls") if cost.get(k) is not None},
        "security_blocked": bool(sec.get("blocked")),
        "resolved_by": arb.get("resolved_by"),
        "checks": {n: v for n, v in checks},
        "log_excerpt": log[:8],
    }


def main():
    with open(CASES_FILE, encoding="utf-8") as f:
        cases = json.load(f)["cases"]
    only = sys.argv[1] if len(sys.argv) > 1 else None
    if only:
        cases = [x for x in cases if x["id"] == only] or \
                [x for x in cases if only.lower() in x["act"].lower()]
        if not cases:
            print(f"未找到用例：{only}")
            return 1
    print(c("bold", "VoucherTutor 演示脚本 —— 四幕真实复核（结论/记录均由引擎实时产生）"))
    records = [run_case(x) for x in cases]
    with open(RECORD_FILE, "w", encoding="utf-8") as f:
        json.dump({"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "records": records}, f, ensure_ascii=False, indent=1)
    print()
    print(c("dim", f"本次运行已存档 → data/demo_run_record.json（答辩可复现凭证）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
