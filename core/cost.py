"""
core/cost.py —— 成本账本（M2）。
目的：让"这次判断花了多少钱、调了几次大模型、用的哪个模型"可被核验，而不是靠人记。

设计要点：
1. 双层账本
   - 全局账本 GLOBAL：进程内累计（跨请求），供 GET /api/v1/cost/summary 汇总；
   - 会话账本：一次判定一个（由 orchestrator 绑定到当前线程），用于把成本挂到
     该次判定的结果 result["cost_log"] 上。
   两者共享同一条 JSONL 流水（data/cost_log.jsonl），保证账目可回溯、可审计。
2. 计价：单价来自 config.LLM_PRICE_IN / LLM_PRICE_OUT（元 / 百万 token），
   可用环境变量覆盖（换模型 / 换供应商时无需改代码）。
3. token 计量：真实 usage 优先；拿不到时按经验值估算并标 estimated=True。
4. 降级留痕：heuristic 降级路径也记一笔（cost=0、llm_invoked 不增），
   用来解释"这次为什么没花大钱"。
5. 容错：账本文件损坏时自动重建（只保留可解析行），任何 IO 异常都不影响主流程。
"""
import json
import os
import threading
import time

import config

# ---------------------------------------------------------------------------
# token 估算（无真实 usage 时的兜底口径）
# ---------------------------------------------------------------------------
def estimate_tokens(text):
    """估算 token 数。

    口径（经验值，属于**估算**，不作结算依据，仅用于成本量级参考）：
      - 中文汉字：1 字 ≈ 0.7 token（汉字单字信息密度高于英文单词）；
      - 其它字符（英文 / 数字 / 标点 / 空白）：按 1 token ≈ 1.6 字符折算。
    真实 usage 可用时以真实值为准（见 estimate=False 的记录）。
    """
    if not text:
        return 0
    cjk = 0
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff":
            cjk += 1
    other = len(text) - cjk
    est = cjk * config.COST_TOKEN_CJK_PER_CHAR + other / config.COST_TOKEN_CHARS_PER_TOKEN
    return int(round(est))


def price_of(prompt_tokens, completion_tokens):
    """按 config 单价表算钱（元）。单价单位为 元 / 百万 token。"""
    p = (prompt_tokens or 0) / 1000000.0 * config.LLM_PRICE_IN
    c = (completion_tokens or 0) / 1000000.0 * config.LLM_PRICE_OUT
    return round(p + c, 8)


class CostLedger:
    """一次判定（或整个进程）的成本账本。线程安全。"""

    def __init__(self, scope="global", session_id=""):
        self.scope = scope
        self.session_id = session_id
        self.calls = []          # 每次调用的明细（含降级留痕）
        self.total_tokens = 0    # 真实消耗 token 累计
        self.api_cost_yuan = 0.0 # 真实 API 费用累计（元）
        self.llm_invoked = 0     # 真实大模型调用次数（降级不计）
        self._models = set()     # 使用过的模型名集合
        self._lock = threading.RLock()

    # -- 记账 --------------------------------------------------------------
    def record(self, model="", prompt_tokens=0, completion_tokens=0, api_cost_yuan=None,
               purpose="", estimated=False, degraded=False, note="", session_id=None):
        """记一笔调用。返回该笔的明细 dict。

        degraded=True 表示"走了降级路径"：cost 记 0、llm_invoked 不增，但仍留痕，
        用于解释这次为什么没有真实调用大模型。
        """
        pt = int(prompt_tokens or 0)
        ct = int(completion_tokens or 0)
        if api_cost_yuan is None:
            cost = 0.0 if degraded else price_of(pt, ct)
        else:
            cost = float(api_cost_yuan)
        entry = {
            "ts": time.time(),
            "model": model or "(unknown)",
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "api_cost_yuan": round(cost, 8),
            "purpose": purpose or "unspecified",
            "estimated": bool(estimated),
            "degraded": bool(degraded),
            "note": note,
            "session_id": session_id if session_id is not None else self.session_id,
        }
        with self._lock:
            self.calls.append(entry)
            if not degraded:
                self.total_tokens += pt + ct
                self.api_cost_yuan = round(self.api_cost_yuan + cost, 8)
                self.llm_invoked += 1
                if model:
                    self._models.add(model)
        return entry

    # -- 汇总 --------------------------------------------------------------
    def snapshot(self, max_calls=50):
        """返回 {total_tokens, api_cost_yuan, llm_invoked, model_used, calls}。"""
        with self._lock:
            calls = list(self.calls)[-max_calls:]
            return {
                "scope": self.scope,
                "session_id": self.session_id,
                "total_tokens": self.total_tokens,
                "api_cost_yuan": round(self.api_cost_yuan, 8),
                "llm_invoked": self.llm_invoked,
                "model_used": sorted(self._models),
                "calls": calls,
                "note": "total_tokens / api_cost_yuan / llm_invoked 只统计真实大模型调用；"
                        "降级路径以 degraded=true 单独留痕（cost=0、不计调用次数）",
            }

    def merge(self, other):
        """把另一个账本并入本账本（用于把会话账本汇总进全局账本）。"""
        if other is None:
            return
        with self._lock:
            for e in list(other.calls):
                self.calls.append(e)
                if not e.get("degraded"):
                    self.total_tokens += (e.get("prompt_tokens") or 0) + (e.get("completion_tokens") or 0)
                    self.api_cost_yuan = round(self.api_cost_yuan + (e.get("api_cost_yuan") or 0.0), 8)
                    self.llm_invoked += 1
                    if e.get("model"):
                        self._models.add(e["model"])

    def reset(self):
        with self._lock:
            self.calls = []
            self.total_tokens = 0
            self.api_cost_yuan = 0.0
            self.llm_invoked = 0
            self._models = set()


# ---------------------------------------------------------------------------
# 全局账本 + 线程局部绑定（一次判定一个账本）
# ---------------------------------------------------------------------------
GLOBAL = CostLedger(scope="global")
_LOCAL = threading.local()


def current_ledger():
    """当前线程绑定的账本（没有则 None）。"""
    return getattr(_LOCAL, "ledger", None)


def bind(ledger):
    """绑定账本到当前线程，返回此前的绑定（便于还原）。"""
    prev = getattr(_LOCAL, "ledger", None)
    _LOCAL.ledger = ledger
    return prev


def unbind(prev):
    """还原绑定。"""
    _LOCAL.ledger = prev


def record_call(model="", prompt_tokens=0, completion_tokens=0, api_cost_yuan=None,
                purpose="", estimated=False, degraded=False, note=""):
    """统一记账入口：写会话账本（若有）+ 全局账本 + 落盘 JSONL。

    真实调用：estimated=False，计入 token / 费用 / llm_invoked。
    降级调用：degraded=True，cost=0、llm_invoked 不增，但留下痕迹。
    """
    led = current_ledger()
    entry = None
    if led is not None:
        entry = led.record(model=model, prompt_tokens=prompt_tokens,
                           completion_tokens=completion_tokens, api_cost_yuan=api_cost_yuan,
                           purpose=purpose, estimated=estimated, degraded=degraded, note=note)
    gent = GLOBAL.record(model=model, prompt_tokens=prompt_tokens,
                          completion_tokens=completion_tokens, api_cost_yuan=api_cost_yuan,
                          purpose=purpose, estimated=estimated, degraded=degraded, note=note)
    if entry is None:
        entry = gent
    append_line(entry)
    return entry


# ---------------------------------------------------------------------------
# 持久化：data/cost_log.jsonl（每行一条，追加写；损坏自动重建不崩）
# ---------------------------------------------------------------------------
def _ensure_dir(path):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)


def append_line(entry, path=None):
    """把一笔明细追加写入 JSONL 账本。任何异常都不向上抛（记账不能拖垮主流程）。"""
    path = path or config.COST_LOG_PATH
    try:
        _ensure_dir(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return True
    except Exception:
        return False


def _rewrite(path, entries):
    """原子重建账本文件（只保留可解析行）。"""
    try:
        _ensure_dir(path)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def load_history(path=None, max_lines=None):
    """读取历史账本；遇到损坏行自动重建文件（只保留可解析行），不抛异常。

    返回 {entries, repaired, lines, total_tokens, api_cost_yuan, llm_invoked, model_used}。
    """
    path = path or config.COST_LOG_PATH
    max_lines = max_lines or config.COST_LOG_MAX_LINES
    entries = []
    repaired = False
    lines = 0
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            raw = f.readlines()
    except FileNotFoundError:
        raw = []
    except Exception:
        raw = []
    if len(raw) > max_lines:
        raw = raw[-max_lines:]
    for line in raw:
        line = line.strip()
        if not line:
            continue
        lines += 1
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                entries.append(obj)
            else:
                repaired = True
        except Exception:
            repaired = True
    if repaired:
        # 文件损坏 -> 自动重建（丢弃坏行，保留可解析行），不崩
        _rewrite(path, entries)
    total_tokens = 0
    cost = 0.0
    invoked = 0
    models = set()
    for e in entries:
        if e.get("degraded"):
            continue
        total_tokens += (e.get("prompt_tokens") or 0) + (e.get("completion_tokens") or 0)
        cost += e.get("api_cost_yuan") or 0.0
        invoked += 1
        if e.get("model"):
            models.add(e["model"])
    return {
        "entries": entries,
        "repaired": repaired,
        "lines": lines,
        "total_tokens": total_tokens,
        "api_cost_yuan": round(cost, 8),
        "llm_invoked": invoked,
        "model_used": sorted(models),
    }
