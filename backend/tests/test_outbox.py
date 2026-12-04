"""Durable conductor: idempotency, restart recovery, retries, and real Redis + Celery when available (spec 8.3, 8.4)."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.conductor import outbox
from app.db import get_engine
from app.main import app
from app.models import AgentRun, Item, OutboxEvent, Project


@pytest.fixture(scope="module")
def demo():
    with TestClient(app) as c:
        c.post("/api/v1/identify", json={"name": "Outbox Tester", "email": "outbox@example.com"})
        return c.post("/api/v1/projects/demo").json()["id"]


def _db():
    return sessionmaker(get_engine(), expire_on_commit=False)()


def test_events_recorded_and_done(demo):
    with _db() as db:
        evs = list(db.scalars(select(OutboxEvent).where(OutboxEvent.project_id == demo)))
    kinds = {e.event for e in evs}
    assert {"BID_DEADLINE_PASSED", "SUBMITTAL_REVIEWED", "LEAD_TIME_UPDATED", "RISK_UPDATED", "WATCH_EVENT_CONFIRMED"} <= kinds or \
        {"SUBMITTAL_REVIEWED", "LEAD_TIME_UPDATED", "RISK_UPDATED"} <= kinds
    assert all(e.status in ("done", "skipped") for e in evs)


def test_idempotent(demo):
    with _db() as db:
        ev = db.scalar(select(OutboxEvent).where(OutboxEvent.project_id == demo, OutboxEvent.event == "LEAD_TIME_UPDATED"))
        n = db.query(AgentRun).filter(AgentRun.project_id == demo).count()
        assert outbox.process(db, ev.id) == "done"                     # already done: nothing re-runs
        assert db.query(AgentRun).filter(AgentRun.project_id == demo).count() == n


def test_restart_recovery(demo):
    """An event committed but never dispatched (process died) is picked up by the sweeper."""
    with _db() as db:
        p = db.get(Project, demo)
        it = db.scalar(select(Item).where(Item.project_id == demo, Item.code == "CH-03"))
        before = db.query(AgentRun).filter(AgentRun.project_id == demo, AgentRun.agent.like("A7%")).count()
        db.add(OutboxEvent(event="SCHEDULE_UPDATED", project_id=p.id, payload={"item_id": it.id}, status="pending"))
        db.commit()
        assert outbox.sweep(db) >= 1
        assert db.query(AgentRun).filter(AgentRun.project_id == demo, AgentRun.agent.like("A7%")).count() == before + 1


def test_failure_retried_then_failed(demo, monkeypatch):
    from app.conductor import workflow
    monkeypatch.setattr(workflow, "on_risk_needed", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("simulated outage")))
    with _db() as db:
        it = db.scalar(select(Item).where(Item.project_id == demo, Item.code == "CH-03"))
        ev = OutboxEvent(event="SCHEDULE_UPDATED", project_id=demo, payload={"item_id": it.id})
        db.add(ev)
        db.commit()
        statuses = [outbox.process(db, ev.id) for _ in range(3)]
        db.commit()
        assert statuses == ["pending", "pending", "failed"] and "simulated outage" in db.get(OutboxEvent, ev.id).error


REDIS = shutil.which("redis-server")


@pytest.mark.skipif(not REDIS, reason="redis-server not installed")
def test_celery_worker_processes_events_and_pubsub():
    """Real Redis broker + Celery worker in a separate process; SSE event crosses processes via pub/sub."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    tmp = tempfile.mkdtemp()
    redis = subprocess.Popen([REDIS, "--port", str(port), "--save", "", "--appendonly", "no"], stdout=subprocess.DEVNULL)
    url = f"redis://127.0.0.1:{port}/0"
    env = {**os.environ, "CELERY_BROKER_URL": url, "REDIS_URL": url, "DATABASE_URL": f"sqlite:///{tmp}/c.db",
           "STORAGE_DIR": f"{tmp}/s", "OUTBOX_DIR": f"{tmp}/o", "SCHEDULER": "off"}
    worker = None
    try:
        time.sleep(0.5)
        worker = subprocess.Popen([sys.executable, "-m", "celery", "-A", "app.conductor.tasks", "worker", "--pool=solo", "-l", "warning"],
                                  env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        code = r'''
import time, redis, os, json
from fastapi.testclient import TestClient
from app.main import app
from app.db import get_engine
from sqlalchemy.orm import sessionmaker
from app.models import OutboxEvent
ps = redis.Redis.from_url(os.environ["REDIS_URL"]).pubsub(); ps.subscribe("pdesk.events")
with TestClient(app) as c:
    c.post("/api/v1/identify", json={"name": "Celery T", "email": "c@example.com"})
    pid = c.post("/api/v1/projects/demo").json()["id"]
deadline = time.time() + 60
S = sessionmaker(get_engine())
while time.time() < deadline:
    with S() as db:
        st = [e.status for e in db.query(OutboxEvent).all()]
    if st and all(s in ("done", "skipped") for s in st) and len(st) >= 4:
        break
    time.sleep(0.5)
seen = set()
while (m := ps.get_message(timeout=0.2)):
    if m["type"] == "message": seen.add(json.loads(m["data"])["type"])
print("STATUSES", sorted(set(st)), len(st)); print("SEEN", sorted(seen))
'''
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120, cwd=os.getcwd()).stdout
        assert "STATUSES ['done']" in out or "STATUSES ['done', 'skipped']" in out, out
        assert "run.finished" in out
    finally:
        if worker:
            worker.kill()
        redis.kill()


def test_dead_letter_visible_and_retryable(demo, monkeypatch):
    from fastapi.testclient import TestClient

    from app.conductor import workflow
    with TestClient(app) as c:
        c.post("/api/v1/identify", json={"name": "Outbox Tester", "email": "outbox@example.com"})
        dl = c.get(f"/api/v1/runs?project_id={demo}").json()["dead_letter"]
        assert dl and "simulated outage" in dl[0]["error"]
        r = c.post(f"/api/v1/runs/dead-letter/{dl[0]['id']}/retry").json()           # outage over: retry succeeds
        assert r["status"] == "done"
        assert not c.get(f"/api/v1/runs?project_id={demo}").json()["dead_letter"]


def test_request_id_and_retention():
    from datetime import timedelta

    from app.conductor.workflow import purge_retention
    from app.models import UsageEvent, now
    with TestClient(app) as c:
        r = c.get("/api/v1/healthz", headers={"X-Request-ID": "abc123"})
        assert r.headers["x-request-id"] == "abc123"
    with _db() as db:
        db.add(UsageEvent(path="/old", method="GET", status=200, latency_ms=1, at=now() - timedelta(days=400)))
        db.commit()
        assert purge_retention(db) >= 1
        assert not db.query(UsageEvent).filter(UsageEvent.path == "/old").count()
