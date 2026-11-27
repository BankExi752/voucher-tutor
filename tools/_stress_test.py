#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""并发压测：吞吐、p50/p95/p99、错误率（回应"单 ECS 单进程、无压测"的质疑）

在服务器本地直接打 127.0.0.1:5000，排除公网网络噪声，测的是引擎本身的能力。
每个请求走完整链路（安全门 → 七角色协商 → 分层仲裁 → 留痕），不使用任何缓存短路。

用法（在服务器上跑）：
    python3 tools/_stress_test.py --levels 1,5,10,20 --each 20
输出：data/stress_report.json
"""
import argparse
import json
import os
import statistics
import sys
import threading
import time
import urllib.request

BASE = os.environ.get("VT_BASE", "http://127.0.0.1:5000")
API_KEY = os.environ.get("VT_API_KEY", "vt_demo_key_2026")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "stress_report.json")

CASES = [
    dict(amount=3000, summary="办公用品 打印纸 墨盒 文具", subject="管理费用-办公费", scene="expense"),
    dict(amount=88000, summary="出差报销 北京-上海 往返机票 高铁票 住宿费", subject="管理费用", scene="travel"),
    dict(amount=12000, summary="客户业务招待餐费 2 人", subject="管理费用-业务招待费", scene="expense"),
    dict(amount=4900, summary="机房设备安装服务", subject="管理费用", scene="purchase"),
    dict(amount=4800, summary="差旅住宿 发票号 INV20240512001", subject="管理费用-差旅费", scene="expense"),
]


def get_token():
    req = urllib.request.Request(BASE + "/api/v1/auth/token",
                                 data=json.dumps({"api_key": API_KEY}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=15).read()).get("token", "")


def one_call(token, idx, timeout=60):
    body = dict(CASES[idx % len(CASES)])
    body["session_id"] = "STRESS_%d_%d" % (int(time.time() * 1000), idx)
    body["lines"] = [{"summary": body["summary"], "debit": body["amount"], "credit": 0},
                     {"summary": "银行存款", "debit": 0, "credit": body["amount"]}]
    req = urllib.request.Request(
        BASE + "/api/v1/voucher/check-json", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "X-VT-Token": token,
                 "X-VT-Nonce": "n%s" % os.urandom(8).hex(),
                 "X-VT-Timestamp": str(int(time.time()))}, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            j = json.loads(r.read().decode())
        dt = (time.time() - t0) * 1000
        return dt, (j.get("decision") or "?"), None
    except Exception as e:
        return (time.time() - t0) * 1000, "ERR", str(e)[:120]


def run_level(token, conc, each):
    lat, errs, decisions = [], [], {}
    lock = threading.Lock()
    counter = {"i": 0}

    def worker():
        while True:
            with lock:
                i = counter["i"]
                counter["i"] += 1
            if i >= each:
                return
            dt, dec, err = one_call(token, i)
            with lock:
                lat.append(dt)
                decisions[dec] = decisions.get(dec, 0) + 1
                if err:
                    errs.append(err)

    t0 = time.time()
    ts = [threading.Thread(target=worker) for _ in range(conc)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    wall = time.time() - t0
    lat.sort()
    def pct(p):
        if not lat:
            return 0
        k = min(len(lat) - 1, int(round(p / 100.0 * (len(lat) - 1))))
        return round(lat[k], 1)
    return {
        "concurrency": conc, "requests": each, "wall_s": round(wall, 2),
        "throughput_rps": round(each / wall, 2) if wall else 0,
        "p50_ms": pct(50), "p95_ms": pct(95), "p99_ms": pct(99),
        "max_ms": round(lat[-1], 1) if lat else 0,
        "mean_ms": round(statistics.mean(lat), 1) if lat else 0,
        "error_rate": round(len(errs) / max(1, each), 4),
        "errors_sample": errs[:3],
        "decisions": decisions,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--levels", default="1,5,10,20")
    ap.add_argument("--each", type=int, default=20)
    args = ap.parse_args()
    token = get_token()
    levels = [int(x) for x in args.levels.split(",") if x.strip()]
    print("压测目标：%s | 模型 %s" % (BASE, os.environ.get("VT_MODEL", "deepseek-chat")))
    print("每档请求数 %d（全部走完整七角色链路，无缓存短路）\n" % args.each)
    rows = []
    for c in levels:
        r = run_level(token, c, args.each)
        rows.append(r)
        print("  并发 %-3d 吞吐 %6.2f req/s  p50 %7.1fms  p95 %7.1fms  p99 %7.1fms  错误率 %.2f%%  判定 %s"
              % (r["concurrency"], r["throughput_rps"], r["p50_ms"], r["p95_ms"], r["p99_ms"],
                 r["error_rate"] * 100, r["decisions"]))
    report = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "target": BASE, "requests_per_level": args.each,
              "note": "全部请求走完整链路（安全门→七角色协商→分层仲裁→留痕）；"
                      "机器为单 ECS 单进程，结论只对该规格成立，横向扩容方式见设计方案第 11 章",
              "levels": rows}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print("\n报告已写入 %s" % OUT)


if __name__ == "__main__":
    main()
