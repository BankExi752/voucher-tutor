"""
VoucherTutor v3 —— ERP 接收端（演示真实 webhook 推送落地的接收方）。
监听 0.0.0.0:9000，接收 /webhook 的 POST 报文，按事件类型落盘到 data/erp_inbox.jsonl。
真实部署时，可把本服务的 URL 替换为金蝶/ SAP 的 API 网关地址。
"""
# ---- VT_SEC_V371 ----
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

INBOX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "erp_inbox.jsonl")
os.makedirs(os.path.dirname(INBOX), exist_ok=True)


class Handler(BaseHTTPRequestHandler):
    def _deny(self, code, msg):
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
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            payload = {"raw": raw.decode("utf-8", "replace")}
        event = payload.get("event", self.path)
        rec = {"ts": time.time(), "event": event, "payload": payload, "client": self.client_address[0]}
        with open(INBOX, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"[ERP-RECV] {event} <- {rec['client']}", flush=True)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"ok": True, "received_event": event}).encode())

    def do_POST(self):
        self._handle()

    def do_GET(self):
        # 健康检查
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true, "service": "erp-receiver"}')

    def log_message(self, *a):
        pass

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("0.0.0.0", 9000), Handler)
    print("ERP receiver listening on 0.0.0.0:9000", flush=True)
    srv.serve_forever()
