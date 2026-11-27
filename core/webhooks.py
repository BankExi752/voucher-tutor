"""
core/webhooks.py —— 生态集成（修复深层问题#4"孤岛系统"）。
- Webhook 推送（不是只拉取）：决策/审批事件主动 POST 到企业系统；
- ERP 适配器：内部决策 -> 金蝶云星空 / SAP 字段映射；
- 审批链状态机：会计初审 -> 主管复审 -> 财务总监终审，流转时触发 webhook。
"""
import json
import time
import urllib.request
import urllib.error

import config

REGISTRY = config.DATA_DIR + "/webhooks.json"


class WebhookRegistry:
    def __init__(self):
        self.hooks = self._load()

    def _load(self):
        try:
            with open(REGISTRY, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []

    def save(self):
        with open(REGISTRY, "w", encoding="utf-8") as f:
            json.dump(self.hooks, f, ensure_ascii=False, indent=2)

    def register(self, tenant, url, events):
        self.hooks.append({"tenant": tenant, "url": url, "events": events, "ts": time.time()})
        self.save()
        return {"ok": True, "total": len(self.hooks)}

    def dispatch(self, event_type, payload, tenant=None):
        results = []
        for h in self.hooks:
            if event_type not in h["events"]:
                continue
            if tenant and h["tenant"] != tenant:
                continue
            try:
                req = urllib.request.Request(h["url"], data=json.dumps(payload).encode(),
                                             method="POST")
                req.add_header("Content-Type", "application/json")
                with urllib.request.urlopen(req, timeout=8) as r:
                    results.append({"url": h["url"], "status": r.status})
            except Exception as e:
                results.append({"url": h["url"], "status": "fail", "error": str(e)[:120]})
        return results


class ERPAdapter:
    """内部决策 -> 企业 ERP 凭证明细字段映射。"""

    @staticmethod
    def map(decision, extracted, erp="kingdee"):
        lines = extracted.get("lines", []) or [extracted]
        base = {
            "voucher_id": extracted.get("session_id", ""),
            "date": extracted.get("date", ""),
            "decision": decision,
            "entries": [{"summary": l.get("summary", ""),
                         "amount": l.get("debit", l.get("credit", 0)),
                         "direction": "debit" if l.get("debit") else "credit"}
                        for l in lines],
        }
        if erp == "kingdee":
            return {"FBillNo": base["voucher_id"], "FDate": base["date"],
                    "FDecision": base["decision"],
                    "FEntity": [{"FEXPENSEITEM": e["summary"], "FAMOUNT": e["amount"]}
                                for e in base["entries"]]}
        if erp == "sap":
            return {"BUKRS": "1000", "BELNR": base["voucher_id"], "BLDAT": base["date"],
                    "DECISION": base["decision"],
                    "ITEMS": [{"SGTXT": e["summary"], "WRBTR": e["amount"]}
                              for e in base["entries"]]}
        return base

    @staticmethod
    def refusal_gate(decision):
        """拒绝门：reject 决策不写出 ERP，转人工。"""
        return decision != "reject"


class ApprovalChain:
    STAGES = ["accountant", "supervisor", "cfo"]

    def __init__(self, session_id, registry: WebhookRegistry):
        self.session_id = session_id
        self.registry = registry
        self.state = "submitted"
        self.history = []

    def advance(self, approver, decision, comment=""):
        if decision == "reject":
            self.state = f"rejected_by_{approver}"
            self._emit("approval.rejected", {"by": approver, "comment": comment})
            return self.state
        # 推进到下一阶段
        idx = self.STAGES.index(approver) if approver in self.STAGES else -1
        self.history.append({"approver": approver, "decision": "approve", "comment": comment, "ts": time.time()})
        if idx >= 0 and idx < len(self.STAGES) - 1:
            self.state = f"pending_{self.STAGES[idx + 1]}"
        else:
            self.state = "approved"
        self._emit("approval.advanced", {"state": self.state, "by": approver})
        return self.state

    def _emit(self, event, payload):
        self.registry.dispatch(event, {"session_id": self.session_id, **payload},
                               tenant=None)
