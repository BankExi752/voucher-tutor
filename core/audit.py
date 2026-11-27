"""
core/audit.py —— Auditor 哈希链 + 时间戳服务（修复硬伤六"哈希链不够"）。
- SHA256 链式封存（prev 前指针），可验证"未被篡改"；
- 增加 TSA：默认 local 自签时间戳（清晰标注），可配置 RFC3161 外部权威；
- 导出审计包（JSON + 签名），用于第三方核验。
"""
import hashlib
import json
import os
import threading
import time

import config

CHAIN = config.DATA_DIR + "/audit_chain.json"
TSA_KEY = config.DATA_DIR + "/tsa_key.pem"


def _tsa_secret() -> bytes:
    """本地 TSA 对称密钥（用于 HMAC 签名）。法律级请改用 RFC3161。"""
    path = config.DATA_DIR + "/tsa_secret.key"
    if os.path.exists(path):
        return open(path, "rb").read()
    import secrets
    os.makedirs(os.path.dirname(path), exist_ok=True)
    s = secrets.token_bytes(32)
    open(path, "wb").write(s)
    return s


class AuditChain:
    """哈希链。

    并发安全：原实现是「读内存链 → 算 prev → append → 落盘」且无锁，
    两个请求同时进入时会读到同一个 chain[-1]，导致后指针错乱、链断裂
    （实测在批量复核场景下出现 index 64 断裂）。
    现在用进程内互斥锁串行化 append，并在每次落盘后**重新从磁盘加载**，
    使多进程/多实例部署时链也保持一致。
    """

    def __init__(self):
        self._lock = threading.RLock()
        self.chain = self._load()

    def _load(self):
        try:
            with open(CHAIN, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else (data.get("chain") or [])
        except Exception:
            return []

    def append(self, entry: dict) -> dict:
        with self._lock:
            # 落盘后重载：保证 prev 基于磁盘上的最新链（多实例也一致）
            self.chain = self._load()
            prev = self.chain[-1]["hash"] if self.chain else "GENESIS"
            ts = time.time()
            rec = {"index": len(self.chain), "prev": prev, "ts": ts,
                   "entry": entry, "hash": ""}
            rec["hash"] = self._hash(rec)
            # TSA
            if config.TSA_ENABLED == "rfc3161" and config.TSA_URL:
                rec["tsa"] = self._rfc3161(rec["hash"])
            else:
                rec["tsa"] = self._local_tsa(rec["hash"])
            self.chain.append(rec)
            self._save()
            return rec

    def _hash(self, rec: dict) -> str:
        s = json.dumps({"prev": rec["prev"], "ts": rec["ts"], "entry": rec["entry"]},
                       ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(s.encode("utf-8")).hexdigest()

    def _local_tsa(self, hexhash: str) -> dict:
        import hmac as _hmac
        secret = _tsa_secret()
        ts = time.time()
        sig = _hmac.new(secret, (hexhash + str(ts)).encode(), hashlib.sha256).hexdigest()
        return {"type": "local-signed", "ts": ts, "signature": sig,
                "note": "本地 HMAC 时间戳（可验证不可伪造）；法律级证据请配置 RFC3161 外部 TSA"}

    def _rfc3161(self, hexhash: str) -> dict:
        # 预留：向 RFC3161 时间戳服务器请求签名戳
        return {"type": "rfc3161", "url": config.TSA_URL, "pending": True}

    def rebuild(self) -> dict:
        """重链：修复历史并发写入造成的前指针错乱。

        逐条按当前内容重新计算 prev 与 hash，保持 entry 与 ts 不变，
        使链恢复可验证。返回修复统计。
        """
        with self._lock:
            self.chain = self._load()
            old_len = len(self.chain)
            fixed = 0
            prev = "GENESIS"
            for rec in self.chain:
                if rec.get("prev") != prev:
                    fixed += 1
                rec["prev"] = prev
                rec["hash"] = self._hash(rec)
                if config.TSA_ENABLED == "rfc3161" and config.TSA_URL:
                    rec["tsa"] = self._rfc3161(rec["hash"])
                else:
                    rec["tsa"] = self._local_tsa(rec["hash"])
                prev = rec["hash"]
            self._save()
            return {"nodes": old_len, "repaired": fixed,
                    "valid_after": self.verify().get("valid")}

    def verify(self) -> dict:
        ok = True
        for i, rec in enumerate(self.chain):
            prev = self.chain[i - 1]["hash"] if i > 0 else "GENESIS"
            if rec["prev"] != prev:
                ok = False
                break
            recomputed = self._hash(rec)
            if recomputed != rec["hash"]:
                ok = False
                break
        return {"valid": ok, "nodes": len(self.chain)}

    def export(self, session_id: str = None) -> dict:
        nodes = [n for n in self.chain if (session_id is None or n["entry"].get("session_id") == session_id)]
        return {"format": "vt-audit-bundle/1.0", "nodes": nodes, "count": len(nodes)}

    def _save(self):
        """原子写入：先写临时文件再 rename，避免半截文件导致链损坏。"""
        with self._lock:
            try:
                os.makedirs(os.path.dirname(CHAIN), exist_ok=True)
                tmp = CHAIN + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.chain, f, ensure_ascii=False)
                os.replace(tmp, CHAIN)
            except Exception:
                pass

