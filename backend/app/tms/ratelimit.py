"""Shared per-key rate limiter (30 req/min per TMS key).

Works across both threads in one worker AND multiple backend worker processes
on the same host using an atomic `fcntl.flock`-guarded sliding window file
(falling back cleanly to in-process threading if flock is unavailable).
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections import deque

try:
    import fcntl
except ImportError:  # pragma: no cover (non-POSIX)
    fcntl = None


class RateLimiterRegistry:
    def __init__(self, max_per_minute: int = 30,
                 state_path: str | None = None,
                 cross_worker: bool = True):
        self._max = max_per_minute
        self._lock = threading.Lock()
        self._windows: dict[str, deque] = {}
        self._cross_worker = cross_worker and fcntl is not None
        self._state_path = state_path or os.path.join(
            tempfile.gettempdir(), f"ndr_rescue_rl_{os.getuid()}_{max_per_minute}.json"
        )

    def _acquire_cross_worker(self, key_id: str) -> tuple[bool, float]:
        """Try to reserve a slot in the cross-process shared state file."""
        now = time.time()
        os.makedirs(os.path.dirname(self._state_path) or ".", exist_ok=True)
        with open(self._state_path, "a+") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                f.seek(0)
                raw = f.read().strip()
                data = json.loads(raw) if raw else {}
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
            hits = [float(t) for t in data.get(key_id, []) if now - float(t) <= 60.0]
            if len(hits) < self._max:
                hits.append(now)
                data[key_id] = hits
                f.seek(0)
                f.truncate()
                f.write(json.dumps(data))
                f.flush()
                return True, 0.0
            sleep_for = max(0.05, 60.0 - (now - hits[0]) + 0.05)
            return False, sleep_for

    def acquire(self, key_id: str, block: bool = True, max_wait: float = 90.0) -> float:
        """Reserve one slot for key_id. Blocks up to max_wait seconds if needed.
        Returns the wait time. Raises TimeoutError if the slot cannot be reserved."""
        deadline = time.monotonic() + max_wait
        waited = 0.0
        while True:
            with self._lock:
                if self._cross_worker:
                    ok, sleep_for = self._acquire_cross_worker(key_id)
                    if ok:
                        return waited
                else:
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
            if self._cross_worker and os.path.exists(self._state_path):
                now = time.time()
                try:
                    with open(self._state_path, "r") as f:
                        fcntl.flock(f.fileno(), fcntl.LOCK_SH)
                        data = json.load(f)
                    return sum(1 for t in data.get(key_id, []) if now - float(t) <= 60.0)
                except Exception:
                    return 0
            window = self._windows.get(key_id)
            now = time.monotonic()
            if not window:
                return 0
            return sum(1 for t in window if now - t <= 60.0)

    def clear(self):
        with self._lock:
            self._windows.clear()
            if self._cross_worker and os.path.exists(self._state_path):
                try:
                    os.remove(self._state_path)
                except OSError:
                    pass


_registry: RateLimiterRegistry | None = None
_registry_lock = threading.Lock()


def get_rate_limiter() -> RateLimiterRegistry:
    global _registry
    with _registry_lock:
        if _registry is None:
            from ..config import settings
            _registry = RateLimiterRegistry(max_per_minute=settings.rate_limit_rpm)
        return _registry
