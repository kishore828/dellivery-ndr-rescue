"""Shared per-key rate limiter (30 req/min per TMS key).

One process, many workers/threads: a sliding-window limiter guarded by a
threading.Lock keeps every API key under its quota no matter which worker
calls it. asyncio code runs TMS calls in worker threads, so a threading
primitive is the correct guard (an asyncio.Lock would not protect threads).
"""
from __future__ import annotations

import threading
import time
from collections import deque


class RateLimiterRegistry:
    def __init__(self, max_per_minute: int = 30):
        self._max = max_per_minute
        self._lock = threading.Lock()
        self._windows: dict[str, deque] = {}

    def acquire(self, key_id: str, block: bool = True, max_wait: float = 90.0) -> float:
        """Reserve one slot for key_id. Blocks up to max_wait seconds if needed.
        Returns the wait time. Raises TimeoutError if the slot cannot be reserved."""
        deadline = time.monotonic() + max_wait
        waited = 0.0
        while True:
            with self._lock:
                window = self._windows.setdefault(key_id, deque())
                now = time.monotonic()
                while window and now - window[0] > 60.0:
                    window.popleft()
                if len(window) < self._max:
                    window.append(now)
                    return waited
                sleep_for = 60.0 - (now - window[0]) + 0.05
            if not block:
                raise TimeoutError("rate limit slot not available")
            if time.monotonic() + sleep_for > deadline:
                raise TimeoutError("rate limit wait exceeded max_wait")
            sleep_for = min(sleep_for, 5.0)
            time.sleep(sleep_for)
            waited += sleep_for

    def snapshot(self, key_id: str) -> int:
        with self._lock:
            window = self._windows.get(key_id)
            now = time.monotonic()
            if not window:
                return 0
            return sum(1 for t in window if now - t <= 60.0)


_registry: RateLimiterRegistry | None = None
_registry_lock = threading.Lock()


def get_rate_limiter() -> RateLimiterRegistry:
    global _registry
    with _registry_lock:
        if _registry is None:
            from ..config import settings
            _registry = RateLimiterRegistry(max_per_minute=settings.rate_limit_rpm)
        return _registry
