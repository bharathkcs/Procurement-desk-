"""Fixed-window rate limiting (spec 12.8: bid links 30 requests/min per token and IP; 22.5: beacons).

Redis (INCR + EXPIRE per window) when REDIS_URL is set, so every API replica shares the count; otherwise an
in-process counter. Keys never contain the raw bid token, only a short hash of it."""
from __future__ import annotations

import hashlib
import os
import threading
import time

_local: dict[str, tuple[int, int]] = {}
_lock = threading.Lock()
_redis = None


def _r():
    global _redis
    url = os.getenv("REDIS_URL")
    if not url:
        return None
    if _redis is None:
        import redis
        _redis = redis.Redis.from_url(url)
    return _redis


def token_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def hit(key: str, limit: int, window_s: int = 60, now: float | None = None) -> tuple[bool, int]:
    """Count one request. Returns (allowed, seconds until the window resets)."""
    now = now if now is not None else time.time()
    window = int(now // window_s)
    retry = int((window + 1) * window_s - now) + 1
    k = f"pdesk:rl:{key}:{window}"
    r = _r()
    if r is not None:
        try:
            n = r.incr(k)
            if n == 1:
                r.expire(k, window_s + 5)
            return n <= limit, retry
        except Exception:
            pass
    with _lock:
        w, n = _local.get(key, (window, 0))
        n = n + 1 if w == window else 1
        _local[key] = (window, n)
        if len(_local) > 50_000:                            # bound memory: drop old windows
            for kk in [kk for kk, (ww, _) in _local.items() if ww < window]:
                _local.pop(kk, None)
    return n <= limit, retry


def reset() -> None:
    with _lock:
        _local.clear()
