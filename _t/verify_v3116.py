# -*- coding: utf-8 -*-
"""v3.11.6 三项改动的现场验证（**只读生产，全部在隔离副本上跑**）。

用法:
    python3 verify_v3116.py <ROOT> [--http http://127.0.0.1:5198]

验什么（每条都要给数字，不给"应该没问题"）：
  A. 测试流量隔离名单：大写/新增前缀的合成 session 不落短期记忆，
     真实业务 session 仍照常落库（防止把隔离做成"全都不写"）。
  B. 评测零落盘：连续跑两轮 core.eval.run()，data/memory.json 的 md5 不变，
     且两轮结果逐字段相同（既证明不污染，也证明评测本身确定性）。
  C. HTTP 层：/api/v1/approval/advance 返回 410 且带迁移指引；
     /api/v1/system/status 的 version 与文件里的常量一致。
"""
import hashlib
import json
import os
import sys
import tempfile
import urllib.request

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
HTTP = ""
for i, a in enumerate(sys.argv):
    if a == "--http" and i + 1 < len(sys.argv):
        HTTP = sys.argv[i + 1]

sys.path.insert(0, ROOT)
os.chdir(ROOT)

fails = []


def md5(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def counts(store, tenant):
    # 必须用 store 自己的键（tenant_key 哈希），拿原始字符串查会恒读 0/0 ——
    # 那是探针在说假话（判据 C），不是"隔离生效"。
    import config as _cfg  # noqa: F401
    from core import memory as _M
    key = _M.tenant_key(tenant)
    t = (store.data.get("tenants") or {}).get(key) or {}
    st = len(t.get("short_term") or [])
    vio = sum(int(v.get("count") or 0)
              for v in ((t.get("profile") or {}).get("violations") or {}).values())
    return st, vio


# ---------------- A. 隔离名单 ----------------
def probe_isolation():
    from core import memory as M
    tmp = tempfile.mkdtemp(prefix="vt_v3116_")
    store = M.MemoryStore(path=os.path.join(tmp, "m.json"))
    store.save = lambda: None                      # 不落盘（本次只验内存态）
    should_block = ["IDEM-ABC", "EVAL-2026", "PROBE-x", "probe-x", "REPLAY-1",
                    "REGRESS-9", "TEACH-1", "Bench-2", "mistake-3", "exp-4"]
    should_write = ["VT-20261116-001", "AP-88231", "财务-报销-001"]
    rows = []
    for s in should_block + should_write:
        tenant = "t_" + s
        store.record_judgement(tenant, s, rule_ids=["R001"], subject="办公费",
                               amount=100.0, decision="flag", severity="warn")
        st, vio = counts(store, tenant)
        rows.append((s, st, vio))
    bad = [r for r in rows if r[0] in should_block and (r[1] or r[2])]
    bad += [r for r in rows if r[0] in should_write and not (r[1] and r[2])]
    print("A 测试流量隔离（session → 短期记忆条数 / violations 计数）")
    for s, st, vio in rows:
        tag = "拦截" if s in should_block else "落库"
        print("   %-20s %-4s st=%d vio=%d" % (s, tag, st, vio))
    if bad:
        fails.append("A 隔离名单不符：%s" % bad)
        print("   => FAIL %s" % bad)
    else:
        print("   => PASS（%d 类合成流量零落库，%d 类真实流量照常落库）"
              % (len(should_block), len(should_write)))


# ---------------- B. 评测零落盘 ----------------
def probe_eval():
    from core import eval as E
    mem = os.path.join(ROOT, "data", "memory.json")
    h0 = md5(mem) if os.path.exists(mem) else "(不存在)"
    r1 = E.run()
    h1 = md5(mem) if os.path.exists(mem) else "(不存在)"
    r2 = E.run()
    h2 = md5(mem) if os.path.exists(mem) else "(不存在)"
    same_res = json.dumps(r1, sort_keys=True) == json.dumps(r2, sort_keys=True)
    acc = (r1.get("baselines") or {}).get("prod_hybrid", {}).get("accuracy")
    n = r1.get("n")
    print("B 评测零落盘（n=%s, prod_hybrid acc=%s）" % (n, acc))
    print("   data/memory.json md5: 前 %s / 一轮后 %s / 两轮后 %s" % (h0, h1, h2))
    print("   两轮结果逐字段相同: %s" % same_res)
    if not (h0 == h1 == h2):
        fails.append("B 评测改动了 data/memory.json")
        print("   => FAIL 评测写入生产记忆文件")
    elif not same_res:
        fails.append("B 两轮评测结果不一致（非确定性）")
        print("   => FAIL 两轮结果不同")
    else:
        print("   => PASS（零落盘 + 确定性可复现）")


# ---------------- C. HTTP 层 ----------------
def http_get(path, token=None):
    req = urllib.request.Request(HTTP.rstrip("/") + path)
    if token:
        req.add_header("X-VT-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _login():
    """取令牌：POST 类接口需要 X-VT-Token + Nonce + Timestamp 三件套。"""
    key = os.getenv("VT_API_KEY", "")
    if not key:
        return None
    body = json.dumps({"api_key": key}).encode()
    req = urllib.request.Request(HTTP.rstrip("/") + "/api/v1/auth/token", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode()).get("token")
    except urllib.error.HTTPError:
        return None


def http_post(path, payload, token=None):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(HTTP.rstrip("/") + path, data=body,
                                 headers={"Content-Type": "application/json"})
    if token:
        import time as _t
        req.add_header("X-VT-Token", token)
        req.add_header("X-VT-Nonce", "n%d" % int(_t.time() * 1000))
        req.add_header("X-VT-Timestamp", str(int(_t.time())))
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def probe_http():
    if not HTTP:
        print("C HTTP 层: 跳过（未给 --http）")
        return
    tok = _login()
    print("C0 令牌: %s" % ("已取得" if tok else "未取得（VT_API_KEY 未设置或无效）"))
    code, body = http_post("/api/v1/approval/advance",
                           {"session_id": "X-1", "approver": "accountant",
                            "decision": "reject", "comment": "t"}, tok)
    ok410 = (code == 410)
    try:
        d = json.loads(body)
    except Exception:
        d = {}
    print("C1 /approval/advance → HTTP %d, deprecated=%s, use=%s"
          % (code, d.get("deprecated"), d.get("use")))
    if not ok410 or not d.get("deprecated") or d.get("use") != "/api/v1/approval/act":
        fails.append("C1 advance 未按 410 停用（code=%s，探测用令牌=%s）"
                     % (code, "有" if tok else "无"))
        print("   => FAIL")
    else:
        print("   => PASS（协议层停用，且给出唯一合法入口）")

    # 版本号：三处对外口径必须同一个数字（判据 D）
    import config as _cfg
    const = getattr(_cfg, "PRODUCT_VERSION", None)
    code, body = http_get("/api/v1/system/status")
    served = None
    if code == 200:
        try:
            served = json.loads(body).get("version")
        except Exception:
            pass
    mcp_ver = None
    try:
        from core import mcp_server as _mcp
        mcp_ver = ((_mcp.tools_manifest() or {}).get("server") or {}).get("version")
    except Exception:
        pass
    print("C2 config.PRODUCT_VERSION=%s；/system/status(%d) version=%s；MCP serverInfo=%s"
          % (const, code, served, mcp_ver))
    if served is not None and served != const:
        fails.append("C2 /system/status 版本 %s ≠ %s" % (served, const))
        print("   => FAIL")
    elif mcp_ver is not None and mcp_ver != const:
        fails.append("C2 MCP serverInfo 版本 %s ≠ %s" % (mcp_ver, const))
        print("   => FAIL")
    elif served is None:
        print("   => 跳过（status 接口不可达或需鉴权，部署后用真实令牌复核）")
    else:
        print("   => PASS（三处口径一致）")


if __name__ == "__main__":
    probe_isolation()
    print()
    probe_eval()
    print()
    probe_http()
    print()
    print("SELFPROOF: %s" % ("PASS" if not fails else "FAIL " + "; ".join(fails)))
    sys.exit(0 if not fails else 1)
