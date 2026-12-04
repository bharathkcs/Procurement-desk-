"""Transactional outbox + dispatcher (spec 8.3/8.4).

`emit()` writes an `outbox_events` row inside the caller's transaction. Dispatch:
- with CELERY_BROKER_URL set: after commit, a Celery task processes the event in a worker;
- otherwise: the event is processed in-process right away (inside a savepoint).
Either way `sweep()` (run by beat every minute) re-dispatches anything left `pending`
or stuck in `processing`, so a crash or restart resumes the chain. Handlers are
idempotent: an event is processed at most once (status check under row lock), and
each agent run inside a handler is keyed by (event id, agent)."""
from __future__ import annotations

import logging
import os
import time
import traceback
from datetime import date, timedelta

from sqlalchemy import event as sa_event
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Item, OutboxEvent, Package, Project, now

log = logging.getLogger("outbox")
MAX_ATTEMPTS = 3


def celery_enabled() -> bool:
    return bool(os.getenv("CELERY_BROKER_URL"))


def emit(db: Session, event: str, project: Project, **payload) -> OutboxEvent:
    ev = OutboxEvent(event=event, project_id=project.id, payload=payload)
    db.add(ev)
    db.flush()
    if celery_enabled():
        pending = db.info.setdefault("outbox_after_commit", [])
        pending.append(ev.id)
    else:
        process(db, ev.id)
    return ev


@sa_event.listens_for(Session, "after_commit")
def _send_after_commit(session):
    ids = session.info.pop("outbox_after_commit", [])
    if ids:
        from app.conductor.tasks import dispatch_event
        for i in ids:
            dispatch_event.delay(i)


def _item(db, payload) -> Item | None:
    return db.get(Item, payload["item_id"]) if payload.get("item_id") else None


def _today(payload) -> date | None:
    return date.fromisoformat(payload["today"]) if payload.get("today") else None


def _handlers():
    from app.conductor import workflow as wf
    return {
        "BID_DEADLINE_PASSED": lambda db, p, pl: wf.on_bid_deadline_passed(db, p, db.get(Package, pl["package_id"]), actor=pl.get("actor", "beat")),
        "SUBMITTAL_REVIEWED": lambda db, p, pl: wf.on_lead_time_needed(db, p, _item(db, pl), today=_today(pl)),
        "AWARD_CONFIRMED": lambda db, p, pl: wf.on_lead_time_needed(db, p, _item(db, pl), today=_today(pl)),
        "LEAD_TIME_UPDATED": lambda db, p, pl: wf.on_risk_needed(db, p, _item(db, pl), today=_today(pl)),
        "SCHEDULE_UPDATED": lambda db, p, pl: wf.on_schedule_updated(db, p, _item(db, pl), pl),
        "SUBMITTAL_RECEIVED": lambda db, p, pl: wf.on_submittal_event(db, p, _item(db, pl), pl),
        "PROJECT_FILES_UPLOADED": lambda db, p, pl: wf.on_project_files_uploaded(db, p, pl),
        "USER_CORRECTION": lambda db, p, pl: wf.on_user_correction(db, p, pl),
        "WATCH_EVENT_CONFIRMED": lambda db, p, pl: wf.on_risk_needed(db, p, _item(db, pl)),
        "RISK_UPDATED": lambda db, p, pl: wf.on_risk_updated(db, p, _item(db, pl), pl),
    }


def process(db: Session, event_id: str) -> str:
    """Process one event idempotently inside a savepoint. Returns the final status."""
    q = select(OutboxEvent).where(OutboxEvent.id == event_id)
    if db.bind.dialect.name == "postgresql":
        q = q.with_for_update(skip_locked=True)
    ev = db.scalar(q)
    if ev is None or ev.status in ("done", "skipped"):
        return ev.status if ev else "missing"
    handler = _handlers().get(ev.event)
    project = db.get(Project, ev.project_id)
    if handler is None or project is None:
        ev.status, ev.processed_at, ev.error = "skipped", now(), "no handler" if handler is None else "project gone"
        db.flush()
        return ev.status
    ev.status, ev.attempts = "processing", ev.attempts + 1
    db.flush()
    from app.conductor.workflow import CURRENT_EVENT
    token = CURRENT_EVENT.set(ev.id)                         # agent runs inside are keyed by (event id, agent)
    try:
        with db.begin_nested():
            handler(db, project, ev.payload)
        ev.status, ev.processed_at, ev.error = "done", now(), None
    except Exception as e:                                  # readable error; retried by sweep() until MAX_ATTEMPTS
        log.warning("event %s %s failed: %s", ev.event, ev.id, e)
        ev.error = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}"
        ev.status = "failed" if ev.attempts >= MAX_ATTEMPTS else "pending"
    finally:
        CURRENT_EVENT.reset(token)
    db.flush()
    return ev.status


def sweep(db: Session, stuck_after_s: int = 300) -> int:
    """Re-dispatch pending events and events stuck in processing (crash/restart recovery)."""
    cutoff = now() - timedelta(seconds=stuck_after_s)
    rows = list(db.scalars(select(OutboxEvent).where(
        (OutboxEvent.status == "pending") | ((OutboxEvent.status == "processing") & (OutboxEvent.created_at < cutoff)))
        .order_by(OutboxEvent.created_at).limit(200)))
    n = 0
    for ev in rows:
        if ev.status == "processing":
            ev.status = "pending"
        if celery_enabled():
            from app.conductor.tasks import dispatch_event
            dispatch_event.delay(ev.id)
        else:
            time.sleep(min(2 ** (ev.attempts - 1), 4) * 0.01 if ev.attempts else 0)   # gentle backoff in-process
            process(db, ev.id)
        n += 1
    db.commit()
    return n
