"""
core/rulestats.py —— 规则命中台账（"规则库不是摆设"的证据）。

每条规则被真实复核命中的次数、最近命中时间、涉及租户数都落盘到
data/rule_hits.json。用途有三：
  1) 页面上给规则台账加"命中次数"列，让评委一眼看到规则是活的；
  2) 反哺规则治理：长期 0 命中的规则要么口径过严、要么字段没采集到，应当复查；
  3) 与评测报告互为印证：评测是离线指标，这里是真实运行的热度分布。
"""
import json
import os
import sys
import threading
import time
import traceback

import config

_PATH = os.path.join(config.DATA_DIR, "rule_hits.json")
_LOCK = threading.RLock()


class RuleStats:
    def __init__(self, path=None):
        self.path = path or _PATH
        self.readonly = False
        self.load_error = None
        self.data = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("rules"), dict):
                return d
            raise ValueError("台账结构不符")
        except FileNotFoundError:
            pass                        # 首次运行：确实还没有台账
        except OSError as e:
            # 【v3.10.8】读不到 ≠ 没有：禁止后续用空台账覆盖磁盘
            self.readonly = True
            self.load_error = "%s: %s" % (type(e).__name__, e)
            print("[rulestats] 严重：规则台账读取失败，已进入只读保护：%s"
                  % self.load_error, file=sys.stderr)
            traceback.print_exc()
        except Exception:
            traceback.print_exc()
        return {"since": time.time(), "total_hits": 0, "rules": {}}

    def save(self):
        if self.readonly:
            print("[rulestats] 只读保护生效：拒绝用空台账覆盖磁盘文件（原因：%s）"
                  % self.load_error, file=sys.stderr)
            return False
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
            return True
        except Exception:
            traceback.print_exc()
            return False

    def record(self, hits, session_id="", tenant=""):
        """记录一次复核命中的所有规则（同一凭证内同一规则只记一次）。"""
        if not hits:
            return
        ids = []
        for h in hits:
            rid = h.get("rule_id") if isinstance(h, dict) else h
            if not rid or rid in ids:
                continue
            ids.append(rid)
        now = time.time()
        with _LOCK:
            # 落盘前重载，兼容多进程/多次部署的并发写入
            self.data = self._load()
            rules = self.data.setdefault("rules", {})
            for rid in ids:
                r = rules.setdefault(rid, {"hits": 0, "sessions": 0,
                                           "tenants": {}, "first": now, "last": now})
                r["hits"] = int(r.get("hits", 0)) + 1
                r["last"] = now
                if session_id:
                    r["sessions"] = int(r.get("sessions", 0)) + 1
                if tenant:
                    t = r.setdefault("tenants", {})
                    t[str(tenant)] = int(t.get(str(tenant), 0)) + 1
            self.data["total_hits"] = int(self.data.get("total_hits", 0)) + len(ids)
            self.data["updated_at"] = now
            self.save()
        return len(ids)

    def get(self, rule_id):
        return (self.data.get("rules") or {}).get(rule_id, {"hits": 0})

    def snapshot(self):
        with _LOCK:
            self.data = self._load()
        return {"total_hits": self.data.get("total_hits", 0),
                "since": self.data.get("since"),
                "updated_at": self.data.get("updated_at"),
                "counted_rules": len(self.data.get("rules") or {}),
                "rules": self.data.get("rules", {})}

    def top(self, k=10):
        rules = self.data.get("rules") or {}
        items = sorted(rules.items(), key=lambda kv: -kv[1].get("hits", 0))
        return [{"rule_id": k2, "hits": v.get("hits", 0)} for k2, v in items[:k]]


STATS = RuleStats()
