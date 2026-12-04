"""Application cache for temperature-0 LLM calls (spec 11.5).

Key = sha256(role, model, prompt_version, input_hash); TTL 7 days. Redis when REDIS_URL is set,
otherwise a bounded in-process dict. Ask-why answers that include conversation history bypass it
(the caller passes cacheable=False)."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections import OrderedDict

TTL_SECONDS = 7 * 24 * 3600
_MAX_LOCAL = 2048
_local: OrderedDict[str, tuple[float, str]] = OrderedDict()
_lock = threading.Lock()
_redis = None


def key(role: str, model: str, prompt_version: str, input_hash: str) -> str:
    return "pdesk:llm:" + hashlib.sha256(f"{role}|{model}|{prompt_version}|{input_hash}".encode()).hexdigest()


def _r():
    global _redis
    url = os.getenv("REDIS_URL")
    if not url:
        return None
    if _redis is None:
        import redis
        _redis = redis.Redis.from_url(url)
    return _redis


def get(k: str) -> dict | None:
    r = _r()
    if r is not None:
        try:
            raw = r.get(k)
            return json.loads(raw) if raw else None
        except Exception:
            return None
    with _lock:
        hit = _local.get(k)
        if hit is None or hit[0] < time.time():
            _local.pop(k, None)
            return None
        _local.move_to_end(k)
        return json.loads(hit[1])


def put(k: str, value: dict) -> None:
    raw = json.dumps(value, default=str)
    r = _r()
    if r is not None:
        try:
            r.setex(k, TTL_SECONDS, raw)
            return
        except Exception:
            pass
    with _lock:
        _local[k] = (time.time() + TTL_SECONDS, raw)
        while len(_local) > _MAX_LOCAL:
            _local.popitem(last=False)


def flush() -> int:
    """Admin 'flush caches'."""
    n = 0
    r = _r()
    if r is not None:
        try:
            for k in r.scan_iter("pdesk:llm:*"):
                r.delete(k)
                n += 1
        except Exception:
            pass
    with _lock:
        n += len(_local)
        _local.clear()
    return n
