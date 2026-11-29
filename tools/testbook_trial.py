# -*- coding: utf-8 -*-
"""测试账套在线试用守护：每天取一批历史凭证入账、复核、留台账。

为什么要这个脚本（以及它不是什么）：
  · 评审要求"测试账套在线跑一段时间"的持续记录，需要"每天真的在跑"的证据；
  · 但**这不是企业正式账套接入**——数据来自本仓库 data/approvals.json 的历史复核记录
    （真跑过系统产生的 1048 条），按科目补平衡分录后回放，属于**团队自建测试账套**；
  · 台账里逐条记原始响应、耗时、结论，任何人可拿同一批数据复跑核对。

台账结构（data/testbook_trial/<YYYY-MM-DD>.json）：
  {date, batch_no, source, endpoint, health, entries:[{seq, voucher, response, elapsed_ms}], summary}

用法：
    python tools/testbook_trial.py --base-url https://1.95.116.232 --insecure --per-day 40
    python tools/testbook_trial.py --report        # 汇总已有台账，输出试用期报告
"""
import argparse
import csv
import glob
import json
import os
import random
import ssl
import sys
import time
import urllib.request
import uuid

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APPROVALS = os.path.join(ROOT, "data", "approvals.json")
OUTDIR = os.path.join(ROOT, "data", "testbook_trial")

# 借方科目按业务场景推定；贷方一律银行存款/应付账款，保证分录平衡
_DEBIT_BY_SCENE = {
    "travel": "管理费用-差旅费",
    "purchase": "库存商品",
    "expense": "管理费用",
}


def _load_pool():
    """从历史复核记录里取可用凭证；按 session_id 排序保证批次稳定可复现。"""
    d = json.load(open(APPROVALS, encoding="utf-8"))
    pool = []
    for k in sorted(d):
        v = d[k]
        if not isinstance(v, dict):
            continue
        if not (v.get("summary") and v.get("amount")):
            continue
        pool.append(v)
    return pool


def _to_voucher(rec):
    """把历史记录还原成 check-json 入参（补平衡分录）。"""
    amt = float(rec.get("amount") or 0)
    scene = rec.get("scene") or "expense"
    subject = rec.get("subject") or "管理费用"
    debit_subj = _DEBIT_BY_SCENE.get(scene, subject)
    summary = rec.get("summary") or ""
    return {
        "summary": summary[:80],
        "amount": amt,
        "subject": subject,
        "scene": scene,
        "lines": [
            {"summary": summary[:60], "debit": amt, "credit": 0, "subject": debit_subj},
            {"summary": "银行存款", "debit": 0, "credit": amt, "subject": "银行存款"},
        ],
    }


def _post(base, path, payload, headers, timeout=90, ctx=None):
    req = urllib.request.Request(
        base.rstrip("/") + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        raw = r.read().decode("utf-8", "replace")
    return json.loads(raw), int((time.time() - t0) * 1000)


def _get(base, path, timeout=30, ctx=None):
    with urllib.request.urlopen(base.rstrip("/") + path, timeout=timeout, context=ctx) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def run_batch(args):
    os.makedirs(OUTDIR, exist_ok=True)
    today = time.strftime("%Y-%m-%d")
    path = os.path.join(OUTDIR, "%s.json" % today)
    if os.path.exists(path) and not args.force:
        print("今天已有台账 %s，跳过（--force 可重跑）" % path)
        return 0

    ctx = ssl._create_unverified_context() if args.insecure else None
    health = _get(args.base_url, "/api/v1/health", ctx=ctx)
    print("health:", health.get("status"), health.get("llm"))

    # 演示令牌：/api/v1/auth/demo 给的是受限 demo 作用域，够 check-json 用
    demo = _post(args.base_url, "/api/v1/auth/demo", {}, None, ctx=ctx)[0]
    tok = demo.get("token")
    if not tok:
        print("取 demo 令牌失败：", demo)
        return 2

    pool = _load_pool()
    day_index = int(time.strftime("%j"))
    rng = random.Random(20261130 + day_index)   # 按日固定种子：同一天重跑结果一致
    picked = rng.sample(pool, min(args.per_day, len(pool)))

    entries, ok = [], 0
    for i, rec in enumerate(picked, 1):
        v = _to_voucher(rec)
        sid = "TB%s%03d%s" % (time.strftime("%Y%m%d"), i, uuid.uuid4().hex[:4])
        hdr = {"X-VT-Token": tok, "X-VT-Nonce": uuid.uuid4().hex,
               "X-VT-Timestamp": str(int(time.time()))}
        try:
            resp, el = _post(args.base_url, "/api/v1/voucher/check-json",
                             dict(v, session_id=sid), hdr, ctx=ctx)
            ok += 1 if resp.get("decision") else 0
        except Exception as e:
            resp, el = {"error": str(e)[:200]}, 0
        entries.append({
            "seq": i, "voucher": v,
            "source_record": rec.get("session_id"),
            "historical_verdict": rec.get("verdict"),
            "response": {k: resp.get(k) for k in ("session_id", "decision", "confidence",
                                                  "need_human", "reject_reason", "error")},
            "elapsed_ms": el,
        })
        print("  %3d/%d %-40s -> %-7s %5dms" % (i, len(picked), v["summary"][:40],
                                               resp.get("decision") or resp.get("error", "?")[:7], el))

    # 结论分布与"与历史结论一致率"：这是试用账套最有信息量的指标
    from collections import Counter
    dist = Counter(e["response"].get("decision") for e in entries)
    paired = [e for e in entries if e["historical_verdict"] and e["response"].get("decision")]
    same = sum(1 for e in paired if e["historical_verdict"] == e["response"]["decision"])
    doc = {
        "date": today,
        "batch_no": len(glob.glob(os.path.join(OUTDIR, "*.json"))) + 1,
        "source": "团队自建测试账套：回放 data/approvals.json 历史复核记录（非企业正式账套）",
        "endpoint": args.base_url + " /api/v1/voucher/check-json",
        "health": {k: health.get(k) for k in ("status", "mode", "llm")},
        "per_day": args.per_day,
        "entries": entries,
        "summary": {
            "n": len(entries),
            "succeeded": ok,
            "decision_dist": dict(dist),
            "avg_ms": round(sum(e["elapsed_ms"] for e in entries) / max(1, len(entries))),
            "same_as_historical": {"agree": same, "n": len(paired),
                                   "rate": round(same / len(paired), 4) if paired else None},
        },
    }
    json.dump(doc, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("\n台账已写入 %s" % os.path.relpath(path, ROOT))
    print("  成功 %d/%d  分布 %s  均耗时 %dms" % (ok, len(entries), dict(dist), doc["summary"]["avg_ms"]))
    return 0 if ok == len(entries) else 1


def report():
    files = sorted(glob.glob(os.path.join(OUTDIR, "*.json")))
    if not files:
        print("还没有台账，先跑一次 run_batch")
        return 2
    rows, days = [], []
    for f in files:
        d = json.load(open(f, encoding="utf-8"))
        s = d["summary"]
        days.append(d["date"])
        rows.append((d["date"], s["n"], s["succeeded"],
                     s["decision_dist"].get("accept", 0), s["decision_dist"].get("flag", 0),
                     s["decision_dist"].get("reject", 0), s["avg_ms"],
                     s["same_as_historical"]["rate"]))
    print("=" * 78)
    print("测试账套在线试用台账（团队自建，非企业正式账套）")
    print("=" * 78)
    print("%-12s %5s %5s %7s %5s %7s %7s %8s" % ("日期", "条数", "成功", "accept", "flag", "reject", "均ms", "同历史"))
    for r in rows:
        print("%-12s %5d %5d %7d %5d %7d %7d %8s" % (r[0], r[1], r[2], r[3], r[4], r[5], r[6],
                                                    "%.3f" % r[7] if r[7] is not None else "-"))
    tot_n = sum(r[1] for r in rows)
    tot_ok = sum(r[2] for r in rows)
    print("-" * 78)
    print("合计 %d 条 / %d 天；成功 %d 条（%.1f%%）；日均 %.1f 条"
          % (tot_n, len(rows), tot_ok, 100.0 * tot_ok / max(1, tot_n), tot_n / max(1, len(rows))))
    print("覆盖日期：%s ~ %s" % (days[0], days[-1]))

    # 同时导出 CSV，方便直接贴进材料
    csv_path = os.path.join(OUTDIR, "试用台账汇总.csv")
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["日期", "条数", "成功", "accept", "flag", "reject", "均耗时ms", "与历史结论一致率"])
        for r in rows:
            w.writerow(r)
    print("汇总 CSV：%s" % os.path.relpath(csv_path, ROOT))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.getenv("VT_BASE_URL", ""))
    ap.add_argument("--insecure", action="store_true")
    ap.add_argument("--per-day", type=int, default=40)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()
    if args.report:
        return report()
    if not args.base_url:
        print("需要 --base-url")
        return 2
    return run_batch(args)


if __name__ == "__main__":
    sys.exit(main())
