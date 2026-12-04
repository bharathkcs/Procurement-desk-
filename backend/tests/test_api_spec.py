"""REST (spec 15) and admin API (spec 22.7) routes added to close the gaps: settings, clarifications, pagination,
admin agents/features/nav/templates/places/watch/AI/secrets/integrations/projects/analytics/maintenance/revert,
analytics sessions (22.5). No network, no LLM provider."""
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import runtime_config
from app.db import get_engine
from app.main import app
from app.models import AdminSession, AnalyticsSession, AuditLog, ContentTemplate

TOKEN, VIEW = os.environ["ADMIN_URL_TOKEN"], os.environ["ADMIN_VIEW_TOKEN"]
A = "/api/v1/admin"
UA_IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"


def _db():
    return sessionmaker(get_engine())()


def _cfg(key):
    with _db() as db:
        return runtime_config.get(db, key)


@pytest.fixture()
def admin():
    with TestClient(app) as c:
        assert c.get(f"/console/{TOKEN}").status_code == 200
        c.post(f"{A}/session/name", json={"name": "Spec Tester"})
        yield c


@pytest.fixture()
def viewer():
    with TestClient(app) as c:
        assert c.get(f"/console/{VIEW}").status_code == 200
        yield c


@pytest.fixture(scope="module")
def user():
    with TestClient(app) as c:
        assert c.post("/api/v1/identify", json={"name": "Spec User", "email": "spec.user@example.com"}).status_code == 200
        yield c


@pytest.fixture(scope="module")
def project(user):
    r = user.post("/api/v1/projects/demo")
    assert r.status_code == 200
    return r.json()


# ------------------------------------------------------------------ REST
def test_settings_get_patch_and_models(user, project):
    s = user.get("/api/v1/settings", params={"project_id": project["id"]}).json()
    assert {"profile", "preferences", "ai_models", "project"} <= set(s)
    assert "roles" in s["ai_models"] and "ml_models" in s["ai_models"] and s["ai_models"]["llm_configured"] is False
    m = user.get("/api/v1/settings/models").json()
    assert m["mode"] and "budget_state" in m and m["llm_configured"] is False

    r = user.patch("/api/v1/settings", json={"profile": {"theme": "dark"}, "preferences": {"notify.min_severity": 7, "ui.density": "compact"},
                                              "project_id": project["id"], "project_settings": {"leadtime.buffer_days": 14}})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["profile"]["theme"] == "dark" and out["preferences"]["notify.min_severity"] == 7
    assert out["project"]["settings"]["leadtime.buffer_days"] == 14
    # update in place, not a second row
    user.patch("/api/v1/settings", json={"preferences": {"notify.min_severity": 8}})
    assert user.get("/api/v1/settings").json()["preferences"]["notify.min_severity"] == 8


@pytest.mark.parametrize("body", [{"preferences": {"no.such.key": 1}}, {"preferences": {"notify.min_severity": 99}},
                                  {"preferences": {"notify.quiet_hours": "25:00-07:00"}}, {"profile": {"theme": "pink"}},
                                  {"project_settings": {"leadtime.buffer_days": 3}}])
def test_settings_patch_rejects_bad_values_as_problem_json(user, body):
    r = user.patch("/api/v1/settings", json=body)
    assert r.status_code == 422 and r.headers["content-type"].startswith("application/problem+json")


def test_settings_patch_is_all_or_nothing(user):
    before = user.get("/api/v1/settings").json()["profile"]["theme"]
    r = user.patch("/api/v1/settings", json={"profile": {"theme": "light" if before == "dark" else "dark"}, "preferences": {"bad.key": 1}})
    assert r.status_code == 422
    assert user.get("/api/v1/settings").json()["profile"]["theme"] == before


def test_post_clarification(user, project):
    pkg = user.get(f"/api/v1/projects/{project['id']}/packages").json()[0]
    r = user.post(f"/api/v1/packages/{pkg['id']}/clarifications", json={"question": "Is freight to site included?",
                                                                         "answer": "Yes, FOR site.", "shared_with_all": True})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert any(c["id"] == cid and c["shared_with_all"] for c in user.get(f"/api/v1/packages/{pkg['id']}/clarifications").json())
    assert user.post(f"/api/v1/packages/{pkg['id']}/clarifications", json={"question": "x?", "vendor": "Nobody Ltd"}).status_code == 422
    assert user.post(f"/api/v1/packages/{pkg['id']}/clarifications", json={"question": ""}).status_code == 422


def test_other_user_cannot_post_clarification(project, user):
    pkg = user.get(f"/api/v1/projects/{project['id']}/packages").json()[0]
    with TestClient(app) as other:
        other.post("/api/v1/identify", json={"name": "Other Person", "email": "other.spec@example.com"})
        assert other.post(f"/api/v1/packages/{pkg['id']}/clarifications", json={"question": "Peek?"}).status_code == 404


def test_cursor_pagination_is_opt_in(user, project):
    full = user.get(f"/api/v1/projects/{project['id']}/items").json()
    assert len(full) == 4
    seen, cursor, pages = [], None, 0
    while True:
        r = user.get(f"/api/v1/projects/{project['id']}/items", params={"limit": 3, **({"cursor": cursor} if cursor else {})})
        assert r.status_code == 200 and isinstance(r.json(), list) and r.headers["X-Total-Count"] == "4"
        seen += [i["code"] for i in r.json()]
        pages += 1
        cursor = r.headers.get("X-Next-Cursor")
        if not cursor:
            break
    assert pages == 2 and seen == [i["code"] for i in full]
    assert "X-Next-Cursor" not in user.get(f"/api/v1/projects/{project['id']}/items").headers
    for path, q in (("/api/v1/projects", {}), (f"/api/v1/projects/{project['id']}/packages", {}), ("/api/v1/alerts", {"project_id": project["id"]})):
        assert user.get(path, params={"limit": 1, **q}).status_code == 200
    bad = user.get(f"/api/v1/projects/{project['id']}/items", params={"limit": 2, "cursor": "%%%"})
    assert bad.status_code == 422 and bad.headers["content-type"].startswith("application/problem+json")


def test_api_not_found_is_problem_json(user):
    r = user.get("/api/v1/projects/no-such-project/items")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/problem+json")


# ------------------------------------------------------------------ analytics sessions (22.5)
def test_beacon_creates_and_updates_session(user):
    h = {"user-agent": UA_IPHONE}
    r = user.post("/api/v1/t", headers=h, json={"session_id": "spec-sess-0001", "screen": "390x844", "language": "ta", "theme": "dark",
                                                 "events": [{"name": "page_view", "path": "/"}, {"name": "page_view", "path": "/items/"}]})
    assert r.status_code == 200 and r.json()["session_id"] == "spec-sess-0001"
    user.post("/api/v1/t", headers=h, json={"session_id": "spec-sess-0001", "events": [{"name": "page_view", "path": "/alerts/"}]})
    with _db() as db:
        s = db.get(AnalyticsSession, "spec-sess-0001")
        assert s.pages == 3 and s.entry_path == "/" and s.exit_path == "/alerts/"
        assert s.device_type == "mobile" and s.os == "iOS" and s.browser == "Safari" and s.screen == "390x844" and s.theme == "dark"
        assert s.user_id is not None and s.ip_trunc is not None


def test_beacon_honours_dnt(user):
    r = user.post("/api/v1/t", headers={"DNT": "1"}, json={"session_id": "spec-sess-dnt", "events": [{"name": "page_view", "path": "/"}]})
    assert r.status_code in (200, 204)
    with _db() as db:
        assert db.get(AnalyticsSession, "spec-sess-dnt") is None


def test_admin_analytics_views_and_csv(admin, user):
    user.post("/api/v1/t", headers={"user-agent": UA_IPHONE}, json={"session_id": "spec-sess-0002", "events": [{"name": "ask", "path": "/ask/"}]})
    rows = admin.get(f"{A}/analytics/sessions", params={"device": "mobile"}).json()
    assert any(r["id"] == "spec-sess-0002" for r in rows) and all(r["device_type"] == "mobile" for r in rows)
    assert "by_country" in admin.get(f"{A}/analytics/geo").json()
    dev = admin.get(f"{A}/analytics/devices").json()
    assert dev["by_device_type"].get("mobile", 0) >= 1 and "by_os" in dev
    feat = admin.get(f"{A}/analytics/features").json()
    assert {"events", "runs_per_agent", "decisions", "funnel"} <= set(feat)
    assert "vendors" in admin.get(f"{A}/analytics/vendors").json()
    for view in ("sessions", "geo", "devices", "features", "vendors"):
        r = admin.get(f"{A}/analytics/export", params={"view": view})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv") and r.text.strip()
    assert admin.get(f"{A}/analytics/export", params={"view": "bogus"}).status_code == 422
    assert admin.get(f"{A}/analytics/export").text.startswith("at,user_id")             # raw events export unchanged


# ------------------------------------------------------------------ admin API (22.7)
def test_admin_sessions_recorded(admin):
    with _db() as db:
        names = [s.actor_name for s in db.scalars(select(AdminSession))]
    assert "Spec Tester" in names and None in names                                     # open + named


def test_agents_patch_preview_save_and_stop(admin):
    p = admin.patch(f"{A}/agents", json={"code": "A6", "settings": {"poll_minutes": 30}, "preview": True}).json()
    assert p["preview"] is True and _cfg("agents.A6.poll_minutes") == 15
    r = admin.patch(f"{A}/agents", json={"code": "A6", "settings": {"poll_minutes": 30}, "reason": "spec test"})
    assert r.status_code == 200 and r.json()["saved"] == ["agents.A6.poll_minutes"]
    assert admin.patch(f"{A}/agents", json={"code": "A6", "settings": {"poll_minutes": 1}}).status_code == 422
    assert admin.patch(f"{A}/agents", json={"code": "A6", "settings": {"simulations": 5000}}).status_code == 422   # other agent's key
    assert admin.patch(f"{A}/agents", json={"code": "Z9"}).status_code == 404
    assert admin.post(f"{A}/agents/A6/stop-runs").json()["agent"] == "A6"
    admin.patch(f"{A}/agents", json={"code": "A6", "settings": {"poll_minutes": 15}})


def test_features_patch_shows_impact_then_applies(admin, user):
    pv = admin.patch(f"{A}/features", json={"changes": {"what_if": False}, "preview": True}).json()
    assert pv["preview"] and any("user(s)" in m for m in pv["impact"])
    assert _cfg("features.what_if") is True
    try:
        assert admin.patch(f"{A}/features", json={"changes": {"what_if": False}, "reason": "spec"}).status_code == 200
        assert _cfg("features.what_if") is False
    finally:
        admin.patch(f"{A}/features", json={"changes": {"what_if": True}})
    assert admin.patch(f"{A}/features", json={"changes": {"nope": False}}).status_code == 422


def test_nav_get_put(admin):
    nav = admin.get(f"{A}/nav").json()
    keys = [i["key"] for i in nav["items"]]
    assert "home" in keys and nav["home_widgets"]
    items = [dict(i) for i in nav["items"]]
    items[0]["label"] = "Start"
    items.reverse()
    for n, i in enumerate(items):
        i["order"] = n
    try:
        out = admin.put(f"{A}/nav", json={"items": items, "home_widgets": [{"key": "top_risks"}, {"key": "needs_you", "visible": False}]}).json()
        assert out["items"][-1]["label"] == "Start" and out["home_widgets"][0]["key"] == "top_risks"
        assert admin.put(f"{A}/nav", json={"items": [{"key": "home", "label": ""}]}).status_code == 422
        assert admin.put(f"{A}/nav", json={"items": [{"key": "evil", "label": "x"}]}).status_code == 422
        assert admin.put(f"{A}/nav", json={"items": items, "home_widgets": [{"key": "bogus"}]}).status_code == 422
    finally:
        orig = [{"key": i["key"], "label": i["label"], "visible": i["visible"], "order": i["order"]} for i in nav["items"]]
        admin.put(f"{A}/nav", json={"items": orig, "home_widgets": nav["home_widgets"]})


def test_template_by_id_jinja_versioned(admin):
    t = admin.get(f"{A}/templates/reminder_v1").json()
    assert t["syntax"] == "jinja2" and "{{ rfq_ref }}" in t["subject"] and "rfq_ref" in t["variables"]
    try:
        r = admin.put(f"{A}/templates/reminder_v1", json={"subject": "Reminder {{ rfq_ref }}", "body": "Hi {{ vendor }}, due {{ deadline }}."})
        assert r.status_code == 200 and r.json()["version"] == 1
        assert runtime_config.render_template(_db(), "reminder_v1", runtime_config.SAMPLE)[0] == "Reminder RFQ-SWG-01"
        assert admin.put(f"{A}/templates/reminder_v1", json={"body": "{{ secret_key }}"}).status_code == 422           # unknown var
        assert admin.put(f"{A}/templates/reminder_v1", json={"body": "{{ vendor "}).status_code == 422                 # syntax
        assert admin.put(f"{A}/templates/reminder_v1", json={"body": "{{ vendor.__class__ }}"}).status_code == 422     # sandbox
        pv = admin.post(f"{A}/templates/reminder_v1/render-preview", json={"subject": "S {{ rfq_ref }}", "body": "B {{ vendor }}"}).json()
        assert pv["subject"] == "S RFQ-SWG-01" and pv["body"].startswith("B Vendor C")
        assert len(admin.get(f"{A}/templates/reminder_v1").json()["history"]) == 1
        assert admin.get(f"{A}/templates/nope").status_code == 404
    finally:
        with _db() as db:
            for row in db.scalars(select(ContentTemplate).where(ContentTemplate.name == "reminder_v1")):
                db.delete(row)
            db.commit()


def test_places_and_watch(admin):
    pts = admin.get(f"{A}/geo-points").json()
    lanes = admin.get(f"{A}/lanes").json()
    assert pts and lanes
    w = admin.get(f"{A}/watch").json()
    assert "weather" in w and w["newsapi"] in ("configured", "no key")
    assert admin.put(f"{A}/watch", json={"gust_kmh_severity_6": 130, "gust_kmh_severity_8": 120}).status_code == 422
    assert admin.put(f"{A}/watch", json={"extra_rss_feeds": ["http://insecure.example.com/rss"]}).status_code == 422
    try:
        r = admin.put(f"{A}/watch", json={"gust_kmh_severity_6": 80, "extra_rss_feeds": ["https://feeds.example.com/maritime.xml"]})
        assert r.status_code == 200, r.text
        from app.agents.a6_global_watch.providers import RSSProvider, _watch_cfg
        assert _watch_cfg()["weather"]["gust_kmh_severity_6"] == 80
        assert "https://feeds.example.com/maritime.xml" in RSSProvider().feeds
    finally:
        admin.put(f"{A}/watch", json={"gust_kmh_severity_6": 90, "extra_rss_feeds": []})


def test_ai_get_and_patch(admin):
    ai = admin.get(f"{A}/ai").json()
    assert "roles" in ai["status"] and ai["temperatures"]["extraction"] == 0.0
    assert all(v in ("not set", "set in environment") or v.startswith("****") for v in ai["provider_keys"].values())
    assert admin.patch(f"{A}/ai", json={"models": {"fast": "not a model"}}).status_code == 422
    assert admin.patch(f"{A}/ai", json={"models": {"nosuchrole": "openai/gpt-x"}}).status_code == 422
    before = _cfg("ai.monthly_budget_usd")
    try:
        assert admin.patch(f"{A}/ai", json={"monthly_budget_usd": 42.0}).status_code == 200
        assert _cfg("ai.monthly_budget_usd") == 42.0
    finally:
        admin.patch(f"{A}/ai", json={"monthly_budget_usd": before})


def test_secret_test_never_reveals_or_calls(admin, monkeypatch):
    import httpx

    def _no_network(*a, **k):
        raise AssertionError("secret test must not call a provider")
    monkeypatch.setattr(httpx.Client, "send", _no_network)
    admin.put(f"{A}/secrets/OPENAI_API_KEY", json={"value": "sk-test-0123456789abcdefghijWXYZ"})
    r = admin.post(f"{A}/secrets/OPENAI_API_KEY/test").json()
    assert r["ok"] is True and r["value"] == "****WXYZ" and r["provider_called"] is False
    assert "0123456789" not in str(r)
    assert admin.post(f"{A}/secrets/SAM_GOV_API_KEY/test").json()["ok"] is False


def test_integrations_admin(admin, user):
    out = admin.get(f"{A}/integrations").json()
    assert {"mailboxes", "smtp", "twilio", "registry_mode"} <= set(out)
    assert admin.post(f"{A}/integrations/smtp/test", json={"to": "ops@example.com"}).status_code == 200    # goes to outbox folder
    assert admin.post(f"{A}/integrations/smtp/test", json={}).status_code == 422
    assert admin.post(f"{A}/integrations/fax/test", json={}).status_code == 404
    assert admin.delete(f"{A}/integrations/nope").status_code == 404


def test_admin_project_export_and_guarded_delete(admin):
    with TestClient(app) as u:
        u.post("/api/v1/identify", json={"name": "Delete Me", "email": "delete.me@example.com"})
        pid = u.post("/api/v1/projects", json={"name": "Throwaway project"}).json()["id"]
    r = admin.get(f"{A}/projects/{pid}/export")
    assert r.status_code == 200 and r.headers["content-type"] in ("application/zip", "application/x-zip-compressed")
    pv = admin.delete(f"{A}/projects/{pid}").json()
    assert pv["preview"] is True
    assert admin.delete(f"{A}/projects/{pid}", params={"confirm": "Throwaway project"}).json() == {"deleted": pid}
    assert admin.get(f"{A}/projects/{pid}/export").status_code == 404
    with _db() as db:
        assert db.scalar(select(AuditLog).where(AuditLog.action == "project.delete", AuditLog.target == "Throwaway project"))


def test_maintenance_endpoint(admin, user):
    try:
        assert admin.post(f"{A}/maintenance", json={"on": True, "message": "Back at 6 pm"}).status_code == 200
        assert user.post("/api/v1/projects", json={"name": "Blocked"}).status_code == 503
    finally:
        admin.post(f"{A}/maintenance", json={"on": False})
    assert _cfg("maintenance.on") is False


def test_config_history_and_revert_to_version(admin):
    k = "ui.default_language"
    admin.put(f"{A}/config/{k}", json={"value": "ta"})
    admin.put(f"{A}/config/{k}", json={"value": "hi"})
    hist = admin.get(f"{A}/config/{k}/history").json()
    assert [h["new_value"] for h in hist[:2]] == ["hi", "ta"]
    v_ta = next(h["version"] for h in hist if h["new_value"] == "ta")
    r = admin.post(f"{A}/config/{k}/revert", json={"to_version": v_ta})
    assert r.status_code == 200 and r.json()["value"] == "ta"
    assert admin.post(f"{A}/config/{k}/revert", json={"to_version": 9999}).status_code == 404
    admin.put(f"{A}/config/{k}", json={"value": "en"})


def test_overview_llm_cost_is_numeric(admin):
    assert isinstance(admin.get(f"{A}/overview").json()["llm_cost_usd"], float)


@pytest.mark.parametrize("method,path,body", [
    ("patch", "/agents", {"code": "A6", "mode": "paused"}), ("post", "/agents/A6/stop-runs", None),
    ("patch", "/features", {"changes": {"what_if": False}}), ("put", "/nav", {"items": []}),
    ("put", "/templates/alert_v1", {"body": "x"}), ("put", "/geo-points", {"value": []}), ("put", "/lanes", {"value": []}),
    ("put", "/watch", {}), ("patch", "/ai", {}), ("post", "/secrets/OPENAI_API_KEY/test", None),
    ("delete", "/integrations/x", None), ("post", "/integrations/smtp/test", {"to": "a@b.co"}), ("delete", "/projects/x", None),
    ("post", "/maintenance", {"on": True}), ("post", "/config/ui.default_language/revert", {"to_version": 1})])
def test_read_only_session_cannot_write(viewer, method, path, body):
    kw = {"json": body} if body is not None else {}
    assert getattr(viewer, method)(A + path, **kw).status_code == 403


@pytest.mark.parametrize("path", ["/nav", "/ai", "/watch", "/integrations", "/analytics/sessions", "/templates/invite_v1"])
def test_new_admin_routes_hide_behind_404(path):
    with TestClient(app) as anon:
        assert anon.get(A + path).status_code == 404
