"""Admin console acceptance criteria AC-AD-01 .. AC-AD-10 (spec 22.9)."""
import json
import logging
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import runtime_config
from app.api import routes_admin
from app.db import get_engine
from app.main import app
from app.ml.train import MODELS
from app.models import UsageEvent

TOKEN, VIEW = os.environ["ADMIN_URL_TOKEN"], os.environ["ADMIN_VIEW_TOKEN"]


@pytest.fixture()
def admin():
    with TestClient(app) as c:
        assert c.get(f"/console/{TOKEN}").status_code == 200
        c.post("/api/v1/admin/session/name", json={"name": "Asha"})
        yield c


@pytest.fixture()
def viewer():
    with TestClient(app) as c:
        assert c.get(f"/console/{VIEW}").status_code == 200
        yield c


@pytest.fixture()
def user():
    with TestClient(app) as c:
        c.post("/api/v1/identify", json={"name": "Normal User", "email": "normal@example.com"})
        yield c


def test_ad01_wrong_token_identical_404_and_lockout():
    with TestClient(app) as c:
        unknown = c.get("/no-such-page")
        wrong = c.get("/console/not-the-token")
        assert wrong.status_code == unknown.status_code == 404 and wrong.content == unknown.content
        routes_admin.STATE.fails.clear()
        for _ in range(10):
            c.get("/console/wrong")
        assert c.get(f"/console/{TOKEN}").status_code == 404                     # 11th attempt from this IP blocked, even with the right token
        routes_admin.STATE.fails.clear()
        with sessionmaker(get_engine())() as db:
            from app.models import AdminAccess
            outcomes = [r.outcome for r in db.scalars(select(AdminAccess))]
        assert "blocked_ip" in outcomes and "bad_token" in outcomes


def test_ad02_token_never_logged(admin, caplog):
    with sessionmaker(get_engine())() as db:
        paths = [e.path for e in db.scalars(select(UsageEvent))]
    assert not any(TOKEN in p for p in paths) and any(p == "/console/***" for p in paths)
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s"', ("1.2.3.4", "GET", f"/console/{TOKEN}"), None)
    for f in logging.getLogger("uvicorn.access").filters:
        f.filter(rec)
    assert TOKEN not in rec.getMessage()
    r = admin.get(f"/console/{TOKEN}")
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["x-robots-tag"] == "noindex"
    assert TOKEN not in r.text


def test_ad03_agent_off_everywhere(admin, user):
    pid = user.post("/api/v1/projects/demo").json()["id"]
    assert admin.put("/api/v1/admin/config/agents.A6.mode", json={"value": "disabled", "reason": "domestic project"}).status_code == 200
    try:
        assert "A6" not in {a["code"] for a in user.get(f"/api/v1/agents?project_id={pid}").json()}
        assert user.post(f"/api/v1/watch/poll?project_id={pid}").status_code == 409
        from app.conductor.workflow import STEP_LOG
        assert any(s["outcome"] == "skipped_disabled" for s in STEP_LOG)
        from app.mcp_server import get_watch_events
        assert get_watch_events(pid)[0]["status"] == "disabled"
    finally:
        admin.put("/api/v1/admin/config/agents.A6.mode", json={"value": "enabled"})


def test_ad04_feature_off_403(admin, user):
    admin.put("/api/v1/admin/config/features.ask_why", json={"value": False})
    try:
        r = user.post("/api/v1/ask", json={"project_id": "x", "question": "anything?"})
        assert r.status_code == 403 and r.json()["type"] == "feature_disabled"
        assert user.get("/api/v1/runtime-config").json()["features.ask_why"] is False
    finally:
        admin.put("/api/v1/admin/config/features.ask_why", json={"value": True})


def test_ad05_audit_and_revert(admin):
    r = admin.put("/api/v1/admin/config/agents.A7.simulations", json={"value": 20000, "reason": "more precision"}).json()
    log = next(a for a in admin.get("/api/v1/admin/audit").json() if a["id"] == r["audit_id"])
    assert log["before"] == 10000 and log["after"]["value"] == 20000 and log["actor"].startswith("Asha @")
    admin.post(f"/api/v1/admin/audit/{r['audit_id']}/revert")
    assert admin.get("/api/v1/admin/config").json()["agents.A7.simulations"] == 10000
    assert admin.get("/api/v1/admin/audit").json()[0]["action"] == "config.revert"


def test_ad06_validation_and_locked(admin, monkeypatch):
    assert admin.put("/api/v1/admin/config/agents.A7.simulations", json={"value": 500}).status_code == 422
    assert admin.put("/api/v1/admin/config/confidence.auto", json={"value": 1.5}).status_code == 422
    assert admin.put("/api/v1/admin/config/templates.invite_v1.subject", json={"value": "Hi {nope}"}).status_code == 422
    monkeypatch.setenv("LLM_MODE", "cloud")
    r = admin.put("/api/v1/admin/config/ai.mode", json={"value": "local"})
    assert r.status_code == 422 and "locked" in r.json()["detail"]


def test_ad07_secret_last4_only(admin):
    out = admin.put("/api/v1/admin/secrets/NEWSAPI_KEY", json={"value": "sk-abcdefgh1a2b"}).json()
    assert out["value"] == "****1a2b"
    listed = json.dumps(admin.get("/api/v1/admin/secrets").json()) + json.dumps(admin.get("/api/v1/admin/audit").json())
    assert "abcdefgh" not in listed
    with sessionmaker(get_engine())() as db:
        assert routes_admin.read_secret(db, "NEWSAPI_KEY") == "sk-abcdefgh1a2b"


@pytest.mark.parametrize("ua,os_,dev,browser", [
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_2) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Safari/605.1.15", "macOS", "desktop", "Safari"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36 Edg/120.0", "Windows", "desktop", "Edge"),
    ("Mozilla/5.0 (X11; Linux x86_64; rv:121.0) Gecko/20100101 Firefox/121.0", "Linux", "desktop", "Firefox"),
    ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36", "Android", "mobile", "Chrome"),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 Safari/604.1", "iOS", "mobile", "Safari"),
    ("Mozilla/5.0 (X11; CrOS x86_64 15633.69.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0 Safari/537.36", "ChromeOS", "desktop", "Chrome"),
])
def test_ad08_user_agents(ua, os_, dev, browser):
    from app.analytics import parse_ua, truncate_ip
    p = parse_ua(ua)
    assert (p["os"], p["device"], p["browser"]) == (os_, dev, browser)
    assert truncate_ip("203.0.113.77") == "203.0.113.0"


def test_ad09_read_only(viewer):
    assert viewer.get("/api/v1/admin/config").status_code == 200
    assert viewer.get("/api/v1/admin/whoami").json()["read_only"] is True
    for method, path, body in [("put", "/api/v1/admin/config/agents.A1.mode", {"value": "paused"}), ("post", "/api/v1/admin/cache/flush", None),
                               ("post", "/api/v1/admin/rotate-url", None), ("patch", "/api/v1/admin/ml-models/lead_time", {"active": False})]:
        assert getattr(viewer, method)(path, **({"json": body} if body else {})).status_code == 403


def test_ad10_failed_gate_model_cannot_activate(admin):
    p = MODELS / "item_matcher" / "model_card.json"
    card = json.loads(p.read_text())
    try:
        p.write_text(json.dumps(card | {"passed_gate": False, "active": False}))
        r = admin.patch("/api/v1/admin/ml-models/item_matcher", json={"active": True})
        assert r.status_code == 422 and "gate" in r.json()["detail"]
    finally:
        p.write_text(json.dumps(card, indent=2))


def test_block_signout_and_rotate(admin, user):
    me = user.get("/api/v1/me").json()
    admin.post(f"/api/v1/admin/users/{me['id']}/block", json={"reason": "left company"})
    assert user.get("/api/v1/me").status_code == 401                         # sessions ended
    with TestClient(app) as again:
        assert again.post("/api/v1/identify", json={"name": "Normal User", "email": "normal@example.com"}).status_code == 403
    admin.post(f"/api/v1/admin/users/{me['id']}/unblock")
    old_state = (routes_admin.STATE.full_hash, routes_admin.STATE.generation)
    new_url = admin.post("/api/v1/admin/rotate-url").json()["new_url"]
    try:
        assert admin.get("/api/v1/admin/config").status_code == 404           # all admin sessions ended
        with TestClient(app) as c:
            assert c.get(f"/console/{TOKEN}").status_code == 404               # old URL dead
            assert c.get(new_url).status_code == 200
    finally:
        routes_admin.STATE.full_hash, _ = old_state
        routes_admin.STATE.generation += 1


def test_maintenance_mode_blocks_writes(admin, user):
    admin.put("/api/v1/admin/config/maintenance.on", json={"value": True})
    try:
        assert user.post("/api/v1/projects", json={"name": "Blocked project"}).status_code == 503
        assert user.get("/api/v1/projects").status_code == 200
    finally:
        admin.put("/api/v1/admin/config/maintenance.on", json={"value": False})
