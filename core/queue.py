"""
core/queue.py —— 并发与容灾（修复硬伤七"demo 级健壮性"）。
- 每租户滑动窗口限流；
- 线程池处理并发上传；
- 单请求超时包装 + 降级（OCD/LLM 失败时不崩溃，返回降级结果）。
"""
import time
import threading
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor

import config

_pool = ThreadPoolExecutor(max_workers=config.WORKER_POOL)
_locks = defaultdict(threading.Lock)
_windows = defaultdict(deque)


class RateLimiter:
    @staticmethod
    def allow(tenant: str) -> bool:
        now = time.time()
        w = _windows[tenant]
        while w and now - w[0] > 60:
            w.popleft()
        if len(w) >= config.PER_TENANT_RPM:
            return False
        w.append(now)
        return True


def submit(fn, *args):
    """提交到线程池（并发处理）。"""
    return _pool.submit(fn, *args)


def with_timeout(fn, timeout=None, fallback=None):
    """单请求超时包装：超时或异常返回 fallback（降级），不拖垮整体。"""
    timeout = timeout or config.REQUEST_TIMEOUT
    done = threading.Event()
    box = {}

    def _run():
        try:
            box["r"] = fn()
        except Exception as e:
            box["e"] = str(e)[:200]
        finally:
            done.set()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    ok = done.wait(timeout)
    if not ok:
        return fallback or {"error": "timeout", "degraded": True}
    if "e" in box:
        return fallback or {"error": box["e"], "degraded": True}
    return box["r"]
