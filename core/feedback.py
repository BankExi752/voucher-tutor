"""
core/feedback.py —— 人工复核反馈闭环（采纳 / 驳回）。

为什么要有这一步：AI 的结论再准也不能替代人的责任。会计点了「采纳」或「驳回」之后，
这条反馈必须落到三处，否则就只是一个好看的按钮：
  1) 反馈台账（data/feedback.json）：谁、什么时候、对哪张票、做了什么决定、理由是什么；
  2) 审计链（core/audit.py append）：反馈动作本身上链，事后可验证没被改过；
  3) 三维记忆（core/memory.py observe_correction）：驳回＋给出正确科目时，
     纠正方向进入长期画像，下次同租户再犯就自动提示（记忆可人工校正的落点）。

同时统计「采纳率」，它就是线上真实可用性的一个代理指标：
采纳率高说明系统提示确实帮上了忙；采纳率低说明规则口径偏离一线习惯，需要复盘。
"""
import json
import os
import time

import config

_PATH = os.path.join(config.DATA_DIR, "feedback.json")

_ADOPT_TEXT = {
    "adopt": "采纳", "reject": "驳回（转人工处理）", "escalate": "升级人工复核",
}


class FeedbackStore:
    def __init__(self, path=None):
        self.path = path or _PATH
        self.data = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("items"), list):
                return d
        except Exception:
            pass
        return {"items": [], "stats": {"adopt": 0, "reject": 0, "escalate": 0}}

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except Exception:
            pass

    def add(self, session_id, human, action, reason="", machine_decision="",
            correct_subject="", tenant=""):
        """记录一条人工复核反馈。action ∈ adopt / reject / escalate。"""
        action = action if action in _ADOPT_TEXT else "adopt"
        item = {
            "session_id": session_id, "tenant": tenant, "human": human,
            "action": action, "action_text": _ADOPT_TEXT.get(action, action),
            "reason": reason, "machine_decision": machine_decision,
            "correct_subject": correct_subject,
            "ts": time.time(),
            "ts_text": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.data = self._load()
        # 同一会话以最后一次反馈为准（避免重复按钮点出一堆垃圾数据）
        self.data["items"] = [x for x in self.data.get("items", [])
                              if x.get("session_id") != session_id]
        self.data.setdefault("items", []).append(item)
        st = self.data.setdefault("stats", {"adopt": 0, "reject": 0, "escalate": 0})
        st[action] = int(st.get(action, 0)) + 1
        self.save()
        return item

    def list(self, limit=50):
        self.data = self._load()
        items = sorted(self.data.get("items", []), key=lambda x: -x.get("ts", 0))
        return items[:limit]

    def stats(self):
        self.data = self._load()
        st = dict(self.data.get("stats") or {})
        total = sum(int(v) for v in st.values())
        return {
            "stats": st, "total": total,
            "adopt_rate": round(float(st.get("adopt", 0)) / total, 4) if total else None,
            "latest": self.list(5),
        }

    def get(self, session_id):
        for x in self.list(1000):
            if x.get("session_id") == session_id:
                return x
        return None


STORE = FeedbackStore()
