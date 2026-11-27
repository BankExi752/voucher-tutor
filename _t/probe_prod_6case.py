# -*- coding: utf-8 -*-
"""生产端到端复核：用真实 API 喂 6 条翻转题，验证扩展账套在生产被走到。

判据 B：不看配置文件写了什么，看线上返回的 decision 与 rule_hits。
关键观测量：
  1) decision 是否等于 expected
  2) rule_hits 里 R044(subject_unknown) 是否消失（扩展包生效的直接痕迹）
  3) sem_hits 是否有语义层独立支撑
用法：python3 _t/probe_prod_6case.py [--dump]
"""
import json, os, sys, time, uuid, urllib.request, io

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

BASE = os.getenv("VT_BASE", "http://127.0.0.1:5000")
APIKEY = os.getenv("VT_API_KEY", "")
SID = "PRODCHK_" + uuid.uuid4().hex[:8]
TOK = None

CASES = [
    ("E221", "flag", {"amount": 4990, "subject": "管理费用-服务费", "scene": "expense",
                      "date": "2024-11-05",
                      "lines": [{"summary": "管理咨询服务费", "debit": 4990, "credit": 0},
                                {"summary": "银行存款付款", "debit": 0, "credit": 4990}]}),
    ("E224", "flag", {"amount": 2000, "subject": "管理费用-其他", "scene": "expense",
                      "date": "2024-08-21",
                      "lines": [{"summary": "其他", "debit": 2000, "credit": 0},
                                {"summary": "支出", "debit": 0, "credit": 2000}]}),
    ("E227", "flag", {"amount": 3800, "subject": "管理费用-维修费", "scene": "expense",
                      "date": "2024-05-15",
                      "lines": [{"summary": "机房设备维保服务", "debit": 3800, "credit": 0},
                                {"summary": "银行存款付款", "debit": 0, "credit": 3800}]}),
    ("E234", "reject", {"amount": 3000, "subject": "管理费用-服务费", "scene": "expense",
                        "date": "2024-09-03",
                        "lines": [{"summary": "境外咨询服务费", "debit": 3000, "credit": 0,
                                   "currency": "USD"},
                                  {"summary": "银行存款付款", "debit": 0, "credit": 3000,
                                   "currency": "CNY"}]}),
    ("E235", "flag", {"amount": 4950, "subject": "管理费用-修理费", "scene": "purchase",
                      "date": "2024-08-08",
                      "lines": [{"summary": "设备安装调试服务", "debit": 4950, "credit": 0},
                                {"summary": "银行存款付款", "debit": 0, "credit": 4950}]}),
    ("E236", "flag", {"amount": 2600, "subject": "管理费用-其他", "scene": "expense",
                      "date": "2024-07-16",
                      "lines": [{"summary": "款项", "debit": 2600, "credit": 0},
                                {"summary": "开支", "debit": 0, "credit": 2600}]}),
]


def req(method, path, body=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    r.add_header("X-VT-Session", SID)
    if TOK:
        r.add_header("X-VT-Token", TOK)
        r.add_header("X-VT-Nonce", uuid.uuid4().hex)
        r.add_header("X-VT-Timestamp", str(int(time.time())))
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body_txt = e.read().decode("utf-8", "replace")
        return {"_http_error": e.code, "_body": body_txt}


def hit_ids(hits):
    out = []
    for h in hits or []:
        if not isinstance(h, dict):
            out.append(str(h))
            continue
        rid = h.get("rule_id") or h.get("rule") or h.get("id") or h.get("code") or "?"
        expr = h.get("expr") or ""
        sev = h.get("severity") or ""
        out.append("%s(%s)/%s" % (rid, expr, sev) if expr else "%s/%s" % (rid, sev))
    return out


def main():
    global TOK
    dump = "--dump" in sys.argv
    tok = req("POST", "/api/v1/auth/token", {"api_key": APIKEY})
    TOK = tok.get("token")
    if not TOK:
        print("AUTH FAILED:", json.dumps(tok, ensure_ascii=False)[:300])
        return 2

    ok = 0
    r044_left = 0
    rows = []
    for cid, expect, inp in CASES:
        payload = dict(inp)
        payload["voucher_no"] = "PRODCHK-" + cid
        payload["summary"] = inp["lines"][0]["summary"]
        r = req("POST", "/api/v1/voucher/upload", payload)
        if dump:
            print("=== %s raw ===" % cid)
            print(json.dumps(r, ensure_ascii=False)[:3000])
            print()
        dec = r.get("decision") or (r.get("result") or {}).get("decision")
        conf = r.get("confidence") or (r.get("result") or {}).get("confidence")
        hits = r.get("rule_hits") or (r.get("result") or {}).get("rule_hits") or []
        sem = r.get("sem_hits") or (r.get("result") or {}).get("sem_hits") or []
        ids = hit_ids(hits)
        has_r044 = any(str(x).startswith("R044") for x in ids)
        if has_r044:
            r044_left += 1
        good = (dec == expect)
        if good:
            ok += 1
        rows.append(dict(id=cid, expect=expect, got=dec, confidence=conf,
                         match=good, r044=has_r044, hits=ids[:8],
                         sem=hit_ids(sem)[:6],
                         http_err=r.get("_http_error")))

    print("=" * 78)
    print("生产端到端 6 条翻转题复核  base=%s" % BASE)
    print("=" * 78)
    for x in rows:
        flag = "OK " if x["match"] else "MISMATCH"
        print("%-5s %s  expect=%-6s got=%-6s conf=%s  R044=%s"
              % (x["id"], flag, x["expect"], x["got"], x["confidence"],
                 "YES(异常)" if x["r044"] else "no"))
        if x["hits"]:
            print("        rule_hits: %s" % ", ".join(x["hits"]))
        if x["sem"]:
            print("        sem_hits : %s" % ", ".join(x["sem"]))
        if x["http_err"]:
            print("        HTTP %s" % x["http_err"])
    print("-" * 78)
    print("decision 一致: %d/%d" % (ok, len(CASES)))
    print("R044 残留(应全为 no): %d/%d" % (r044_left, len(CASES)))
    print("VERDICT:", "PASS" if ok == len(CASES) and r044_left == 0 else "FAIL")
    return 0 if ok == len(CASES) and r044_left == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
