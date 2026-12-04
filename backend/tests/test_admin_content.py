"""Admin: content strings per language, templates (preview, test send, used by product), announcements, places, live/people."""
import os
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import app

TOKEN = os.environ["ADMIN_URL_TOKEN"]


@pytest.fixture()
def admin():
    with TestClient(app) as c:
        c.get(f"/console/{TOKEN}")
        c.post("/api/v1/admin/session/name", json={"name": "Asha"})
        yield c


def test_i18n_and_override(admin):
    with TestClient(app) as u:
        ta = u.get("/api/v1/i18n/ta").json()
        assert ta["Settings"] == "அமைப்புகள்" and u.get("/api/v1/i18n/hi").json()["Settings"] == "सेटिंग्स"
        admin.put("/api/v1/admin/content/strings", json={"key": "Settings", "lang": "ta", "text": "அமைவுகள்"})
        assert u.get("/api/v1/i18n/ta").json()["Settings"] == "அமைவுகள்"
        admin.put("/api/v1/admin/content/strings", json={"key": "Settings", "lang": "ta", "text": None})
        assert u.get("/api/v1/i18n/ta").json()["Settings"] == "அமைப்புகள்"
    assert any(a["action"] == "content.edit" for a in admin.get("/api/v1/admin/audit").json())


def test_templates_preview_test_and_used(admin):
    p = admin.post("/api/v1/admin/templates/reminder_v1/preview", json={"subject": "Hi {vendor}", "body": "Closes {deadline}"}).json()
    assert p["subject"].startswith("Hi Vendor C") and "20 Dec 2026" in p["body"]
    assert admin.post("/api/v1/admin/templates/reminder_v1/preview", json={"subject": "{vendor.__class__}", "body": "x"}).status_code == 422
    sent = admin.post("/api/v1/admin/templates/alert_v1/test", json={"to": "ops@example.com"}).json()
    assert sent["subject"].startswith("[TEST] Severity 9")
    admin.put("/api/v1/admin/config/templates.receipt_v1.subject", json={"value": "Got it: {receipt_no}"})
    from app import runtime_config
    from app.db import get_engine
    from sqlalchemy.orm import sessionmaker
    with sessionmaker(get_engine())() as db:
        runtime_config.reset_cache()
        assert runtime_config.render_template(db, "receipt_v1", runtime_config.SAMPLE)[0] == "Got it: RCPT-SWG-01-003-v1-ABC123"
    admin.put("/api/v1/admin/config/templates.receipt_v1.subject", json={"value": "Receipt {receipt_no}: {rfq_ref}"})


def test_announcement_window(admin):
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    later = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    a = admin.post("/api/v1/admin/announcements", json={"text": "Planned downtime Sunday", "tone": "warning", "starts_at": past, "ends_at": later}).json()
    f = admin.post("/api/v1/admin/announcements", json={"text": "Future note", "starts_at": later}).json()
    with TestClient(app) as u:
        texts = [x["text"] for x in u.get("/api/v1/announcements/active").json()]
    assert "Planned downtime Sunday" in texts and "Future note" not in texts
    assert admin.post("/api/v1/admin/announcements", json={"text": "bad", "starts_at": later, "ends_at": past}).status_code == 422
    for x in (a, f):
        admin.delete(f"/api/v1/admin/announcements/{x['id']}")


def test_places_override_validated_and_used(admin):
    from app.config import load_yaml
    pts = admin.get("/api/v1/admin/places").json()["geo_points"]
    assert admin.put("/api/v1/admin/config/places.geo_points", json={"value": [{"code": "X", "name": "Bad", "kind": "moon", "lat": 0, "lon": 0, "aliases": ["x"]}]}).status_code == 422
    new = pts + [{"code": "COL", "name": "Port of Colombo", "kind": "port", "lat": 6.95, "lon": 79.84, "aliases": ["Colombo"]}]
    assert admin.put("/api/v1/admin/config/places.geo_points", json={"value": new}).status_code == 200
    from app import runtime_config
    runtime_config.reset_cache()
    assert any(p["code"] == "COL" for p in load_yaml("geo_points.yaml")["points"])
    from app.agents.a6_global_watch.agent import match_location
    assert match_location("Colombo port closed")["code"] == "COL"
    admin.put("/api/v1/admin/config/places.geo_points", json={"value": None})
    runtime_config.reset_cache()
    assert not any(p["code"] == "COL" for p in load_yaml("geo_points.yaml")["points"])


def test_live_and_people(admin):
    with TestClient(app) as u:
        u.post("/api/v1/identify", json={"name": "Live Person", "email": "live@example.com"})
        u.get("/api/v1/projects")
    live = admin.get("/api/v1/admin/analytics/live").json()
    assert any(x["user"] == "Live Person" for x in live)
    ppl = admin.get("/api/v1/admin/analytics/people").json()
    pid = next(x["id"] for x in ppl if x["name"] == "Live Person")
    assert any(e["path"] == "/api/v1/projects" for e in admin.get(f"/api/v1/admin/analytics/people/{pid}").json())
