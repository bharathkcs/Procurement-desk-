"""Event bus for SSE (spec 5.5). With REDIS_URL set, events go through Redis pub/sub so every process
(API replicas, Celery workers, MCP server) reaches every open browser; otherwise in-process."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from collections import deque

log = logging.getLogger("events")
CHANNEL = "pdesk.events"
_subscribers: set[tuple[asyncio.Queue, asyncio.AbstractEventLoop | None]] = set()
_recent: deque = deque(maxlen=50)
_redis = None
_listener_started = False


def _r():
    global _redis
    url = os.getenv("REDIS_URL")
    if not url:
        return None
    if _redis is None:
        import redis
        _redis = redis.Redis.from_url(url)
    return _redis


def _deliver(msg: dict) -> None:
    _recent.append(msg)
    if msg.get("type") == "config.changed":
        from app import runtime_config
        for k in msg.get("keys", []):
            runtime_config._cache.pop(k, None)          # other processes reload the key at once
    for q, loop in list(_subscribers):
        try:
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(q.put_nowait, msg)
            else:
                q.put_nowait(msg)
        except Exception:
            pass


def _listen() -> None:
    ps = _r().pubsub()
    ps.subscribe(CHANNEL)
    for m in ps.listen():
        if m.get("type") == "message":
            try:
                _deliver(json.loads(m["data"]))
            except Exception:
                log.exception("bad event")


def start_listener() -> None:
    global _listener_started
    if _r() is not None and not _listener_started:
        _listener_started = True
        threading.Thread(target=_listen, daemon=True, name="redis-events").start()


def publish(event_type: str, payload: dict) -> None:
    msg = {"type": event_type, **payload}
    r = _r()
    if r is not None:
        try:
            r.publish(CHANNEL, json.dumps(msg, default=str))
            return
        except Exception:
            log.warning("redis publish failed; delivering locally")
    _deliver(msg)


def subscribe() -> asyncio.Queue:
    start_listener()
    q: asyncio.Queue = asyncio.Queue(maxsize=100)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    _subscribers.add((q, loop))
    return q


def unsubscribe(q: asyncio.Queue) -> None:
    for item in list(_subscribers):
        if item[0] is q:
            _subscribers.discard(item)


def sse_format(msg: dict) -> str:
    return f"event: {msg['type']}\ndata: {json.dumps(msg, default=str)}\n\n"
