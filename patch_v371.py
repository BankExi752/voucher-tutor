# -*- coding: utf-8 -*-
"""VoucherTutor v3.7.1 安全加固补丁（幂等，可重复执行）。

修复范围（P0 + P1）：
  P0-1  GET 分层鉴权：自证类接口公开，其余 /api/ 必须持有效令牌
  P0-2  复核明细按 scope 分级：demo 令牌脱敏 + 排除评测集用例 + 强制租户过滤
  P0-3  /api/v1/eval/run 改读磁盘快照；重算需 admin 令牌
  P0-4  时间戳窗口校验、nonce 加锁、前端不再内置 api_key（改服务端注入受限 demo 令牌）
  P1    ERP 接收端签名 + body 上限、安全响应头、CORS 收窄、do_HEAD、
        全局限流、body 上限、连接断开异常兜底、隐藏 Server 版本

只改 app.py / config.py / static/index.html / erp_receiver.py 四个文件，
判定逻辑（core/*）与规则库（data/rules.json）零改动。

用法：python patch_v371.py [目标根目录，默认同级 app/]
"""
import os
import re
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "app")
APP = os.path.join(ROOT, "app.py")
CFG = os.path.join(ROOT, "config.py")
HTML = os.path.join(ROOT, "static", "index.html")
ERP = os.path.join(ROOT, "erp_receiver.py")
MARK = "VT_SEC_V371"


_NL = {}


def rd(p):
    with open(p, "rb") as f:
        b = f.read()
    # 源码树里 app.py/config.py 是 CRLF、前端/ERP 是 LF，统一按 LF 打补丁，
    # 写回时恢复各自原风格，避免整文件换行噪声。
    _NL[p] = b.count(b"\r\n") > 0
    return b.decode("utf-8").replace("\r\n", "\n")


def wr(p, s):
    if _NL.get(p):
        s = s.replace("\n", "\r\n")
    with open(p, "wb") as f:
        f.write(s.encode("utf-8"))


def must(cond, msg):
    if not cond:
        raise SystemExit("PATCH FAILED: " + msg)


def sub1(s, old, new, tag):
    must(old in s, "anchor not found: " + tag)
    return s.replace(old, new, 1)


SEC_BLOCK = r'''
# ---- VT_SEC_V371: v3.7.1 安全加固（补丁插入，勿手改本段）----
import threading

_SEC_LOCK = threading.Lock()
_RATE = {}                       # (ip, kind) -> [ts, ...]

# 只放「自证 / 健康检查」类、不含业务明细的只读接口。
# 其余 /api/ GET 一律要求 X-VT-Token（前端由服务端注入受限 demo 令牌）。
_PUBLIC_GET = frozenset({
    "/api/v1/health", "/api/v1/system/stack", "/api/v1/rules/audit",
    "/api/v1/agents/roles", "/api/v1/agentarts/health",
    "/api/v1/system/status", "/api/v1/eval/run",
})
# demo 令牌只禁止「会改动全局规则 / 外联 / 触发全量重算」的高危端点；
# 审批、反馈、教学、报告刷新等演示交互仍需可用。
_DEMO_DENY_POST = frozenset({
    "/api/v1/rules/add", "/api/v1/webhook/register", "/api/v1/webhook/dispatch",
    "/api/v1/eval/snapshot", "/api/v1/agentarts/invoke",
    "/api/v1/agent/tool", "/api/v1/agent/step",
})
# 昂贵 POST 单独限流（GET 读缓存不受影响）
_EXPENSIVE_POST = frozenset({
    "/api/v1/eval/snapshot", "/api/v1/eval/refresh", "/api/v1/eval/ablation",
    "/api/v1/agentarts/invoke",
})
_DEMO_TOKEN = {"tok": "", "exp": 0}
_EVAL_SNAPSHOT_PATH = os.path.join(config.DATA_DIR, "eval_snapshot.json")
_MAX_BODY = 8 * 1024 * 1024


def _issue_token(tenant, scope, ttl):
    tok = uuid.uuid4().hex
    with _SEC_LOCK:
        TOKENS[tok] = {"tenant": tenant, "exp": _now() + ttl, "scope": scope}
    return {"token": tok, "tenant_id": tenant, "ttl": ttl, "scope": scope}


def _demo_token():
    """前端展示用的受限令牌：进程内复用，到期自动续签，不落盘。"""
    with _SEC_LOCK:
        t = _DEMO_TOKEN["tok"]
        if t and _DEMO_TOKEN["exp"] > _now() + 60 and t in TOKENS:
            return t
    d = _issue_token("tenant_demo", "demo", config.DEMO_TOKEN_TTL)
    with _SEC_LOCK:
        _DEMO_TOKEN.update(tok=d["token"], exp=_now() + config.DEMO_TOKEN_TTL)
    return d["token"]


def _token_info(tok):
    info = TOKENS.get(tok or "")
    if not info or info["exp"] < _now():
        return {}
    return info


def _eval_snapshot():
    """只读快照，杜绝匿名 GET 触发 240 题实时计算（成本放大 / DoS 面）。"""
    try:
        with open(_EVAL_SNAPSHOT_PATH, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and d.get("n"):
            return d
    except Exception:
        pass
    return {"n": 0, "baselines": {}, "tiers": {},
            "note": "快照未生成；管理员可调用 POST /api/v1/eval/snapshot 生成"}


def _write_eval_snapshot():
    d = evmod.run()
    tmp = _EVAL_SNAPSHOT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, _EVAL_SNAPSHOT_PATH)
    return d


def _is_eval_record(sid):
    """评测集用例写入生产库时沿用用例 ID 作 session_id，展示视图需排除。"""
    return bool(re.match(r"^(EV\d*[-_]|H\d{2}|E\d{3}|FP\d+|TEACH|VT-TEST)",
                         str(sid or ""), re.I))
# ---- VT_SEC_V371 END ----
'''

AUTH_OLD_START = "    # ---------------- 鉴权 ----------------"
AUTH_OLD_END = "    # ---------------- 路由 ----------------"

AUTH_NEW = r'''    # ---------------- 鉴权 ----------------
    def _rate_ok(self):
        """按客户端 IP 的滑动窗口限流；auth / 昂贵计算端点单独收紧。"""
        ip = self.client_address[0] if self.client_address else "?"
        path = self.path.split("?")[0]
        auth = path.startswith("/api/v1/auth/")
        expensive = self.command == "POST" and path in _EXPENSIVE_POST
        if auth:
            limit, kind = config.RATE_AUTH_PER_MIN, "auth"
        elif expensive:
            limit, kind = config.RATE_EVAL_PER_MIN, "eval"
        else:
            limit, kind = config.RATE_LIMIT_PER_MIN, "api"
        key = (ip, kind)
        now = _now()
        # 管理员令牌（服务端评测 / 运维批量调用）不受通用桶限制；
        # 换发令牌与昂贵计算仍走各自独立的限流桶。
        if not auth and not expensive and (
                _token_info(self.headers.get("X-VT-Token")).get("scope") == "admin"):
            return True
        with _SEC_LOCK:
            arr = _RATE.setdefault(key, [])
            arr[:] = [t for t in arr if now - t < 60]
            if len(arr) >= limit:
                return False
            arr.append(now)
            if len(_RATE) > 4096:
                for k in [k for k, v in _RATE.items() if not v or now - v[-1] > 300]:
                    _RATE.pop(k, None)
        return True

    def _get_auth_ok(self):
        """GET 分层：自证类接口公开，其余 /api/ 与 /mcp 必须持有效令牌。

        令牌可来自 X-VT-Token 头，或同源 Cookie（供页面里 <a href> 直开的
        报告类 GET 自动携带）。命中后回写 header，供后续 scope 判定复用。
        """
        path = self.path.split("?")[0]
        if path in _PUBLIC_GET:
            return True
        if not path.startswith("/api/") and path != "/mcp":
            return True
        tok = self.headers.get("X-VT-Token")
        if not tok:
            m = re.search(r"(?:^|;\s*)vt_demo=([a-f0-9]{32})",
                          self.headers.get("Cookie") or "")
            if m and _token_info(m.group(1)):
                tok = m.group(1)
                self.headers["X-VT-Token"] = tok
        return bool(_token_info(tok))

    def _cors_origin(self):
        origin = self.headers.get("Origin") or ""
        host = self.headers.get("Host") or ""
        try:
            if origin and urlparse(origin).netloc == host:
                return origin
        except Exception:
            pass
        return ""

    def _auth_ok(self):
        """POST 鉴权：令牌 + scope + 时间戳窗口 + nonce 防重放。"""
        path = self.path.split("?")[0]
        if path.endswith("/auth/token") or path == "/api/v1/auth/demo":
            return True
        # 服务端到服务端（智果 AgentArts HTTP 插件等）：专用工具密钥通道
        tk = self.headers.get("X-VT-Tool-Key")
        if tk and config.TOOL_KEY and tk == config.TOOL_KEY and (
                path in config.TOOL_PATHS
                or path.startswith("/api/v1/agentarts/node")):
            return True
        info = _token_info(self.headers.get("X-VT-Token"))
        if not info:
            return False
        if info.get("scope") == "demo" and path in _DEMO_DENY_POST:
            return False
        nonce = self.headers.get("X-VT-Nonce")
        ts = self.headers.get("X-VT-Timestamp")
        if not nonce or not ts:
            return False
        # v3.7.1：时间戳必须在窗口内。此前只判非空，旧报文换个 nonce 即可无限重放。
        try:
            if abs(_now() - int(ts)) > config.TS_WINDOW_SEC:
                return False
        except (TypeError, ValueError):
            return False
        with _SEC_LOCK:
            if nonce in NONCES and _now() - NONCES[nonce] < 60:
                return "replay"
            NONCES[nonce] = _now()
            for k in [k for k, v in NONCES.items() if _now() - v >= 60]:
                NONCES.pop(k, None)
        return True

    def handle(self):
        # 公网扫描器断开连接时不再把 BrokenPipe 堆栈打进 journal
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_HEAD(self):
        path = self.path.split("?")[0]
        ok = path in _PUBLIC_GET or path in ("/", "/index.html")
        self.send_response(200 if ok else 404)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", "0")
        self.end_headers()

'''


def patch_app():
    s = rd(APP)
    if MARK in s:
        # 幂等复跑：只兜底同步版本号
        if 'PRODUCT_VERSION = "3.7.0"' in s:
            wr(APP, s.replace('PRODUCT_VERSION = "3.7.0"',
                              'PRODUCT_VERSION = "3.7.1"', 1))
            return "app.py version bumped"
        return "already patched"
    if 'PRODUCT_VERSION = "3.7.0"' in s:
        s = s.replace('PRODUCT_VERSION = "3.7.0"',
                      'PRODUCT_VERSION = "3.7.1"', 1)
    s = sub1(s, "NONCES = {}          # nonce -> ts  (防重放)\n",
             "NONCES = {}          # nonce -> ts  (防重放)\n" + SEC_BLOCK,
             "NONCES anchor")
    s = sub1(s, "class Handler(BaseHTTPRequestHandler):\n",
             "class Handler(BaseHTTPRequestHandler):\n"
             "    server_version = 'VoucherTutor'\n"
             "    sys_version = ''\n", "class anchor")

    # 整段替换鉴权块
    i, j = s.find(AUTH_OLD_START), s.find(AUTH_OLD_END)
    must(i > 0 and j > i, "auth block bounds")
    s = s[:i] + AUTH_NEW + s[j:]

    # _send：安全头 + CORS 收窄
    s = sub1(s, '''        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)''',
             '''        _co = self._cors_origin()
        if _co:
            self.send_header("Access-Control-Allow-Origin", _co)
            self.send_header("Vary", "Origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)''', "_send headers")

    # do_GET / do_POST 入口：限流 + GET 鉴权 + body 上限
    s = sub1(s, '''    def do_GET(self):
        path = self.path.split("?")[0]
''',
             '''    def do_GET(self):
        path = self.path.split("?")[0]
        if not self._rate_ok():
            return self._send(429, {"error": "rate limit exceeded"})
        if not self._get_auth_ok():
            return self._send(401, {"error": "unauthorized"})
''', "do_GET head")
    s = sub1(s, '''    def do_POST(self):
        ok = self._auth_ok()
''',
             '''    def do_POST(self):
        if not self._rate_ok():
            return self._send(429, {"error": "rate limit exceeded"})
        try:
            if int(self.headers.get("Content-Length", 0) or 0) > _MAX_BODY:
                return self._send(413, {"error": "payload too large"})
        except ValueError:
            pass
        ok = self._auth_ok()
''', "do_POST head")

    # 新端点：demo 令牌、评测快照重算（admin）
    s = sub1(s, '''            if path == "/api/v1/auth/token":
                return self._send(200, self._token(data))
''',
             '''            if path == "/api/v1/auth/token":
                return self._send(200, self._token(data))
            if path == "/api/v1/auth/demo":
                t = _demo_token()
                return self._send(200, {"token": t, "tenant_id": "tenant_demo",
                                       "ttl": config.DEMO_TOKEN_TTL, "scope": "demo"})
            if path == "/api/v1/eval/snapshot":
                return self._send(200, _write_eval_snapshot())
''', "auth/token route")

    # eval/run 改读快照
    s = sub1(s, '''            if path == "/api/v1/eval/run":
                return self._send(200, evmod.run())
''',
             '''            if path == "/api/v1/eval/run":
                return self._send(200, _eval_snapshot())
''', "eval/run route")

    # 明细详情仅 admin
    s = sub1(s, '''            m_v = re.match(r"/api/v1/vouchers/([A-Za-z0-9_\\-]+)", path)
            if m_v:
                return self._send(200, self._voucher_detail(m_v.group(1)))
''',
             '''            m_v = re.match(r"/api/v1/vouchers/([A-Za-z0-9_\\-]+)", path)
            if m_v:
                if (_token_info(self.headers.get("X-VT-Token")).get("scope")
                        or "demo") != "admin":
                    return self._send(403, {"error": "admin required"})
                return self._send(200, self._voucher_detail(m_v.group(1)))
''', "voucher detail route")

    # _token 统一走 _issue_token（带 scope）
    s = sub1(s, '''    def _token(self, data):
        key = data.get("api_key")
        if key not in config.API_KEYS:
            return {"error": "invalid api_key"}
        tok = uuid.uuid4().hex
        TOKENS[tok] = {"tenant": config.API_KEYS[key], "exp": _now() + config.TOKEN_TTL}
        return {"token": tok, "tenant_id": config.API_KEYS[key], "ttl": config.TOKEN_TTL}
''',
             '''    def _token(self, data):
        key = data.get("api_key")
        if key not in config.API_KEYS:
            return {"error": "invalid api_key"}
        return _issue_token(config.API_KEYS[key], "admin", config.TOKEN_TTL)
''', "_token")

    # _static 注入受限 demo 令牌 + 同源 Cookie
    s = sub1(s, '''            with open(os.path.join(ROOT, "static", name), "rb") as f:
                body = f.read()
''',
             '''            with open(os.path.join(ROOT, "static", name), "rb") as f:
                body = f.read()
            _dt = _demo_token()
            if b"__VT_TOKEN_VALUE__" in body:
                body = body.replace(b"__VT_TOKEN_VALUE__",
                                    json.dumps(_dt).encode("utf-8"))
''', "_static inject")
    s = sub1(s, '''            self.send_header("Expires", "0")
            self.end_headers()
''',
             '''            self.send_header("Expires", "0")
            self.send_header("Set-Cookie",
                             "vt_demo=%s; Path=/; SameSite=Lax; Max-Age=%d"
                             % (_dt, config.DEMO_TOKEN_TTL))
            self.end_headers()
''', "_static cookie")

    # _voucher_list 按 scope 分级
    i = s.find("    def _voucher_list(self):")
    must(i > 0, "_voucher_list head")
    j = s.find("    def ", i + 10)
    must(j > i, "_voucher_list tail")
    s = s[:i] + '''    def _voucher_list(self):
        """复核记录列表：v3.7.1 起按令牌 scope 分级。

        admin（真实 api_key 签发）看全量；demo（前端注入的展示令牌）只看本租户、
        脱敏后、且排除评测集用例的记录，避免冻结题面与内部标识外泄。
        """
        info = _token_info(self.headers.get("X-VT-Token"))
        scope = info.get("scope") or "demo"
        tenant = info.get("tenant") or "tenant_demo"
        decision = self._q("decision", "")
        keyword = self._q("keyword", "")
        try:
            limit = max(1, min(1000, int(self._q("limit", "200"))))
        except Exception:
            limit = 200
        items = VDB.list(tenant=tenant, limit=limit,
                         decision=decision or None, keyword=keyword or None)
        for it in items:
            for k in ("amount", "confidence", "uncertainty", "suggested_score"):
                try:
                    it[k] = round(float(it.get(k) or 0), 4)
                except Exception:
                    it[k] = 0
        if scope == "admin":
            return {"items": items, "count": len(items),
                    "stats": VDB.stats(tenant),
                    "db_path": VDB.path.replace(
                        os.path.dirname(os.path.abspath(__file__)), "<APP_ROOT>"),
                    "scope": "admin"}
        shown = [it for it in items if not _is_eval_record(it.get("session_id"))]
        clean = []
        for i2, it in enumerate(shown[:50]):
            d = {k: v for k, v in it.items()
                 if k not in ("session_id", "case_id", "input_hash", "tenant")}
            d["seq"] = i2 + 1
            clean.append(d)
        return {"items": clean, "count": len(clean), "stats": VDB.stats(tenant),
                "scope": "demo", "filtered": len(items) - len(shown),
                "note": "展示视图已脱敏并排除评测集用例；全量明细需管理员令牌"}

''' + s[j:]

    wr(APP, s)
    return "app.py patched"


CFG_BLOCK = '''
# ---- VT_SEC_V371: v3.7.1 安全参数（可由凭据文件覆盖）----
DEMO_TOKEN_TTL = int(os.getenv("VT_DEMO_TOKEN_TTL", "3600"))
TS_WINDOW_SEC = int(os.getenv("VT_TS_WINDOW_SEC", "300"))
RATE_LIMIT_PER_MIN = int(os.getenv("VT_RATE_PER_MIN", "180"))
RATE_AUTH_PER_MIN = int(os.getenv("VT_RATE_AUTH_PER_MIN", "12"))
RATE_EVAL_PER_MIN = int(os.getenv("VT_RATE_EVAL_PER_MIN", "5"))
ERP_WEBHOOK_SECRET = os.getenv("VT_ERP_WEBHOOK_SECRET", "")
'''


def patch_cfg():
    s = rd(CFG)
    if MARK in s:
        return "already patched"
    wr(CFG, s.rstrip() + "\n" + CFG_BLOCK)
    return "config.py patched"


def patch_html():
    s = rd(HTML)
    if "__VT_TOKEN_VALUE__" in s:
        return "already patched"
    s = sub1(s, "<head>",
             '<head>\n<script>window.__VT_DEMO_TOKEN__=__VT_TOKEN_VALUE__;</script>',
             "head inject")
    s = sub1(s, "let TOKEN = null, TENANT = null",
             'let TOKEN = (typeof window.__VT_DEMO_TOKEN__!=="undefined" && '
             'window.__VT_DEMO_TOKEN__) ? window.__VT_DEMO_TOKEN__ : null, TENANT = null',
             "TOKEN init")
    s = sub1(s,
             "<p><b>第 1 步 · 换发访问令牌</b>：点击下方按钮（或用 curl）。演示密钥 "
             "<code>vt_demo_key_2026</code> 内置于本页，换发的 token 有效期 3600 秒。</p>",
             "<p><b>第 1 步 · 换发访问令牌</b>：页面加载时由服务端注入一枚受限演示令牌"
             "（<code>scope=demo</code>、有有效期、可随时轮换）。管理员密钥不下发前端，"
             "明细数据与重算类操作需管理员令牌。</p>",
             "judge note")
    s = sub1(s, """    var r=await fetch('/api/v1/auth/token',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({api_key:'vt_demo_key_2026'})});
    var d=await r.json();
    var tok=d.token||d.access_token||'';
""", "    var tok=TOKEN||'';\n", "judgeGetToken")
    s = sub1(s, """    const j=await post("/api/v1/auth/token",{api_key:"vt_demo_key_2026"});
    TOKEN=j.token;TENANT=j.tenant_id;
""", """    TENANT="tenant_demo";
    if(!TOKEN){toast("无法获取演示令牌，请刷新页面");return;}
""", "boot token")
    s = sub1(s, """    var tokR=await fetch('/api/v1/auth/token',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({api_key:'vt_demo_key_2026'})});
    var tok=(await tokR.json()).token || "";
""", '    var tok=TOKEN||"";\n', "runTeach token")
    s = sub1(s, """async function post(p,b){const r=await fetch(API+p,{method:"POST",headers:hd(),body:JSON.stringify(b)});
  try{return await r.json();}catch(e){return {error:"返回解析失败"};}}
async function getp(p){const r=await fetch(API+p,{headers:hd()});try{return await r.json();}catch(e){return {error:"返回解析失败"};}}
""", """async function refreshDemoToken(){
  try{const r=await fetch('/api/v1/auth/demo',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
      const d=await r.json(); if(d.token) TOKEN=d.token;}catch(e){}
  return TOKEN;
}
async function post(p,b){
  let r=await fetch(API+p,{method:"POST",headers:hd(),body:JSON.stringify(b)});
  if(r.status===401){await refreshDemoToken();r=await fetch(API+p,{method:"POST",headers:hd(),body:JSON.stringify(b)});}
  try{return await r.json();}catch(e){return {error:"返回解析失败"};}}
async function getp(p){
  let r=await fetch(API+p,{headers:hd()});
  if(r.status===401){await refreshDemoToken();r=await fetch(API+p,{headers:hd()});}
  try{return await r.json();}catch(e){return {error:"返回解析失败"};}}
""", "post/getp 401 retry")
    must("vt_demo_key_2026" not in s, "hardcoded api_key still present")
    wr(HTML, s)
    return "index.html patched"


def patch_erp():
    s = rd(ERP)
    if MARK in s:
        return "already patched"
    s = sub1(s, '''import json
import time
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
''',
             '''# ---- VT_SEC_V371 ----
import json
import time
import os
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 64 * 1024


def _secret():
    """凭据优先从 systemd LoadCredential 私有目录读（本服务不 import config）。"""
    v = os.getenv("VT_ERP_WEBHOOK_SECRET", "")
    if v:
        return v
    d = os.getenv("CREDENTIALS_DIRECTORY", "")
    p = os.path.join(d, "vouchertutor.env") if d else ""
    if p and os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("VT_ERP_WEBHOOK_SECRET="):
                        return line.split("=", 1)[1].strip().strip('"').strip("'")
        except Exception:
            pass
    return ""


ERP_SECRET = _secret()
''', "erp imports")
    s = sub1(s, '''    def _handle(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(n) if n else b""
''',
             '''    def _deny(self, code, msg):
        body = json.dumps({"ok": False, "error": msg}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n > MAX_BODY:
            return self._deny(413, "payload too large")
        # 本机回环（主服务 webhook 推送）视为可信；外部请求必须带共享密钥。
        peer = self.client_address[0] if self.client_address else ""
        if peer not in ("127.0.0.1", "::1"):
            key = self.headers.get("X-VT-Erp-Key", "")
            if not ERP_SECRET or not hmac.compare_digest(key, ERP_SECRET):
                return self._deny(401, "unauthorized")
        raw = self.rfile.read(n) if n else b""
''', "erp _handle")
    s = sub1(s, "    def log_message(self, *a):\n        pass\n",
             '''    def log_message(self, *a):
        pass

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
''', "erp handle")
    wr(ERP, s)
    return "erp_receiver.py patched"


if __name__ == "__main__":
    print("target:", ROOT)
    for f in (APP, CFG, HTML, ERP):
        must(os.path.isfile(f), "missing " + f)
    for fn in (patch_app, patch_cfg, patch_html, patch_erp):
        print(fn.__name__, "->", fn())
    print("VT_SEC_V371 OK")
