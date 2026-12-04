"""Admin console API, the remaining routes of spec 22.7 (agents, features, nav, templates by id, places and watch,
AI models, secrets test, integrations, project export/delete, analytics views, maintenance, revert to version).
Registered on the same `/api/v1/admin` router as routes_admin (imported at its end). Every write needs a full
(not read-only) session and creates an audit row; risky saves return an impact preview first."""
from __future__ import annotations

import csv
import io
import json
import os
import re
from collections import defaultdict
from datetime import timedelta, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import runtime_config
from app.analytics import client_ip, truncate_ip
from app.api.routes_admin import Admin, _actor, admin, api, impact, read_secret, writer
from app.db import get_session
from app.models import (AgentRun, AnalyticsSession, AuditLog, Bid, ConfigHistory, ContentTemplate, Decision, Integration, Invite,
                        NavItem, Package, Project, SecretRow, UsageEvent, User, now)


def _set(db: Session, request: Request, a: Admin, key: str, value, reason: str | None):
    try:
        return runtime_config.set_value(db, key, value, _actor(a, request), reason, truncate_ip(client_ip(request)))
    except runtime_config.ConfigError as e:
        raise HTTPException(422, f"{key}: {e}")


def _validate_all(changes: dict) -> None:
    errors = {}
    for k, v in changes.items():
        try:
            runtime_config.validate(k, v)
        except runtime_config.ConfigError as e:
            errors[k] = str(e)
    if errors:
        raise HTTPException(422, {"errors": errors})


def _impact_all(db: Session, changes: dict) -> list[str]:
    out = []
    for k, v in changes.items():
        msg = impact(db, k, v)
        if msg != "No other features are affected.":
            out.append(msg)
    return out


def _feature_impact(db: Session, key: str, value) -> str | None:
    if key.startswith("features.") and value is False:
        n_users = db.scalar(select(func.count()).select_from(User))
        label = runtime_config.REGISTRY[key].description
        return f"Hides {label} for {n_users} user(s); its routes return 403 feature_disabled and its schedulers stop."
    return None


class ChangesIn(BaseModel):
    changes: dict
    reason: str | None = None
    preview: bool = False                      # true = validate and return the impact only, change nothing


def _apply(db: Session, request: Request, a: Admin, changes: dict, reason: str | None, preview: bool) -> dict:
    _validate_all(changes)
    imp = _impact_all(db, changes) + [m for k, v in changes.items() if (m := _feature_impact(db, k, v))]
    if preview:
        return {"preview": True, "impact": imp or ["No other features are affected."]}
    ids = [_set(db, request, a, k, v, reason).id for k, v in changes.items()]
    db.commit()
    return {"saved": list(changes), "audit_ids": ids, "impact": imp, "message": "Live in a few seconds."}


# ------------------------------------------------------------------ agents
class AgentPatch(BaseModel):
    code: str
    mode: str | None = None
    settings: dict = {}
    reason: str | None = None
    preview: bool = False


@api.patch("/agents")
def patch_agent(body: AgentPatch, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    if body.code not in runtime_config.AGENTS:
        raise HTTPException(404, "Unknown agent.")
    changes = {}
    if body.mode is not None:
        changes[f"agents.{body.code}.mode"] = body.mode
    for k, v in body.settings.items():
        key = k if k.startswith("agents.") else f"agents.{body.code}.{k}"
        if not key.startswith(f"agents.{body.code}.") or key not in runtime_config.REGISTRY:
            raise HTTPException(422, f"'{k}' is not a setting of {body.code}.")
        changes[key] = v
    return _apply(db, request, a, changes, body.reason, body.preview)


@api.post("/agents/{code}/stop-runs")
def stop_runs(code: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    """'Stop now' (22.4 step 5): cancel this agent's queued or running runs cleanly; finished runs are untouched."""
    if code not in runtime_config.AGENTS:
        raise HTTPException(404, "Unknown agent.")
    stopped = 0
    for r in db.scalars(select(AgentRun).where(AgentRun.agent.like(f"{code}%"), AgentRun.status.in_(("queued", "running", "waiting_user")))):
        r.status, r.error, r.ended_at = "failed", "Stopped by administrator", now()
        stopped += 1
    db.add(AuditLog(actor=_actor(a, request), action="agent.stop_runs", target=code, before=None, after={"stopped": stopped}))
    db.commit()
    return {"agent": code, "stopped": stopped}


# ------------------------------------------------------------------ features
@api.patch("/features")
def patch_features(body: ChangesIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    changes = {(k if k.startswith("features.") else f"features.{k}"): v for k, v in body.changes.items()}
    unknown = [k for k in changes if k not in runtime_config.REGISTRY]
    if unknown:
        raise HTTPException(422, f"Unknown feature(s): {', '.join(unknown)}")
    return _apply(db, request, a, changes, body.reason, body.preview)


# ------------------------------------------------------------------ menus and Home widgets
NAV_ICONS = {"home": "home", "packages": "folder", "items": "id-card", "alerts": "bell", "agents": "robot", "activity": "history",
             "ask": "search", "settings": "gear"}
NAV_FEATURE = {"alerts": "features.global_watch", "ask": "features.ask_why"}


@api.get("/nav")
def get_nav(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    nav = runtime_config.get(db, "ui.nav") or []
    rows = {r.key: r for r in db.scalars(select(NavItem))}
    items = [{"key": n["key"], "label": n.get("label", n["key"]), "visible": n.get("visible", True), "order": i,
              "icon": rows[n["key"]].icon if n["key"] in rows else NAV_ICONS.get(n["key"]),
              "required_feature": NAV_FEATURE.get(n["key"])} for i, n in enumerate(nav)]
    return {"items": items, "home_widgets": runtime_config.get(db, "ui.home_widgets")}


class NavIn(BaseModel):
    items: list[dict]
    home_widgets: list[dict] | None = None
    reason: str | None = None


@api.put("/nav")
def put_nav(body: NavIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    known = set(NAV_ICONS)
    seen = set()
    for it in body.items:
        if it.get("key") not in known or it["key"] in seen:
            raise HTTPException(422, f"Menu item '{it.get('key')}' is unknown or repeated.")
        if not str(it.get("label", "")).strip() or len(str(it["label"])) > 40:
            raise HTTPException(422, f"Menu item '{it['key']}' needs a label of 1-40 characters.")
        seen.add(it["key"])
    ordered = sorted(body.items, key=lambda x: x.get("order", 0))
    nav = [{"key": it["key"], "label": str(it["label"]).strip(), "visible": bool(it.get("visible", True))} for it in ordered]
    _set(db, request, a, "ui.nav", nav, body.reason)
    for i, it in enumerate(ordered):
        row = db.get(NavItem, it["key"]) or NavItem(key=it["key"], label_key=f"nav.{it['key']}")
        row.icon, row.order, row.visible = it.get("icon") or NAV_ICONS.get(it["key"]), i, bool(it.get("visible", True))
        row.required_feature = NAV_FEATURE.get(it["key"])
        db.merge(row)
    if body.home_widgets is not None:
        allowed = {"needs_you", "agent_status", "top_risks", "since_yesterday"}
        if any(w.get("key") not in allowed for w in body.home_widgets):
            raise HTTPException(422, f"Home widgets must be from: {', '.join(sorted(allowed))}.")
        _set(db, request, a, "ui.home_widgets", [{"key": w["key"], "visible": bool(w.get("visible", True))} for w in body.home_widgets],
             body.reason)
    db.commit()
    return get_nav(a, db)


# ------------------------------------------------------------------ templates by id (content_templates, Jinja2 sandbox)
CHANNEL = {"alert_sms_v1": "sms"}


def _template_out(db: Session, name: str) -> dict:
    row = runtime_config.active_template(db, name)
    if row is not None:
        return {"id": name, "name": name, "channel": row.channel, "subject": row.subject, "body": row.body, "version": row.version,
                "syntax": "jinja2", "variables": sorted(runtime_config._TV[name])}
    subj = runtime_config.get(db, f"templates.{name}.subject") if f"templates.{name}.subject" in runtime_config.REGISTRY else None
    body = runtime_config.get(db, f"templates.{name}.body") or ""
    to_j = lambda t: re.sub(r"\{(\w+)\}", r"{{ \1 }}", t) if t else t  # noqa: E731  show built-in text in Jinja2 syntax
    return {"id": name, "name": name, "channel": CHANNEL.get(name, "email"), "subject": to_j(subj), "body": to_j(body), "version": 0,
            "syntax": "jinja2", "variables": sorted(runtime_config._TV[name]), "built_in": True}


@api.get("/templates/{tid}")
def get_template(tid: str, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    if tid not in runtime_config._TV:
        raise HTTPException(404, "Template not found.")
    out = _template_out(db, tid)
    out["history"] = [{"version": r.version, "active": r.active} for r in
                      db.scalars(select(ContentTemplate).where(ContentTemplate.name == tid).order_by(ContentTemplate.version.desc()))]
    return out


class TplIn(BaseModel):
    subject: str | None = None
    body: str
    channel: str | None = None
    reason: str | None = None


@api.put("/templates/{tid}")
def put_template(tid: str, body: TplIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    if tid not in runtime_config._TV:
        raise HTTPException(404, "Template not found.")
    channel = body.channel or CHANNEL.get(tid, "email")
    if channel not in ("email", "sms", "whatsapp", "voice"):
        raise HTTPException(422, "Channel must be email, sms, whatsapp or voice.")
    try:
        runtime_config.validate_jinja_template(tid, body.subject, body.body)
        runtime_config.render_jinja(body.subject, body.body, runtime_config.SAMPLE)        # must render with sample data
    except runtime_config.ConfigError as e:
        raise HTTPException(422, str(e))
    except Exception as e:
        raise HTTPException(422, f"Template does not render: {e}")
    before = _template_out(db, tid)
    ver = (db.scalar(select(func.max(ContentTemplate.version)).where(ContentTemplate.name == tid)) or 0) + 1
    for r in db.scalars(select(ContentTemplate).where(ContentTemplate.name == tid, ContentTemplate.active.is_(True))):
        r.active = False
    db.add(ContentTemplate(name=tid, channel=channel, subject=body.subject, body=body.body, variables=sorted(runtime_config._TV[tid]),
                           version=ver, active=True))
    db.add(AuditLog(actor=_actor(a, request), action="template.edit", target=tid, before={"subject": before["subject"], "body": before["body"]},
                    after={"subject": body.subject, "body": body.body, "version": ver, "reason": body.reason}))
    db.commit()
    from app.conductor import events
    events.publish("config.changed", {"keys": [f"templates.{tid}"]})
    return _template_out(db, tid)


@api.post("/templates/{tid}/render-preview")
def preview_jinja(tid: str, body: TplIn, a: Admin = Depends(admin)):
    if tid not in runtime_config._TV:
        raise HTTPException(404, "Template not found.")
    try:
        runtime_config.validate_jinja_template(tid, body.subject, body.body)
        subj, text = runtime_config.render_jinja(body.subject, body.body, runtime_config.SAMPLE)
    except runtime_config.ConfigError as e:
        raise HTTPException(422, str(e))
    except Exception as e:
        raise HTTPException(422, f"Template does not render: {e}")
    return {"subject": subj, "body": text}


# ------------------------------------------------------------------ places and routes, watch
@api.get("/geo-points")
def get_geo_points(a: Admin = Depends(admin)):
    from app.config import load_yaml
    return load_yaml("geo_points.yaml")["points"]


@api.get("/lanes")
def get_lanes(a: Admin = Depends(admin)):
    from app.config import load_yaml
    return load_yaml("lanes.yaml")["lanes"]


class ListIn(BaseModel):
    value: list | None
    reason: str | None = None


@api.put("/geo-points")
def put_geo_points(body: ListIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    log = _set(db, request, a, "places.geo_points", body.value, body.reason)
    db.commit()
    return {"saved": "places.geo_points", "audit_id": log.id, "message": "Watch list rebuilt on the next poll."}


@api.put("/lanes")
def put_lanes(body: ListIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    log = _set(db, request, a, "places.lanes", body.value, body.reason)
    db.commit()
    return {"saved": "places.lanes", "audit_id": log.id, "message": "Route strips and risk use the new lanes."}


@api.get("/watch")
def get_watch(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    from app.agents.a6_global_watch.providers import _watch_cfg
    cfg = _watch_cfg()
    return {"keywords": cfg.get("risk_keywords"), "extra_rss_feeds": runtime_config.get(db, "watch.extra_rss_feeds") or [],
            "env_rss_feeds": [u for u in os.getenv("WATCH_EXTRA_RSS_FEEDS", "").split(",") if u.strip()],
            "weather": cfg.get("weather"), "rubric": cfg.get("rubric"),
            "newsapi": "configured" if os.getenv("NEWSAPI_KEY") else "no key", "gdelt": os.getenv("GDELT_ENABLED", "true")}


class WatchIn(BaseModel):
    keywords: list[str] | None = None
    extra_rss_feeds: list[str] | None = None
    gust_kmh_severity_6: int | None = None
    gust_kmh_severity_8: int | None = None
    reason: str | None = None


@api.put("/watch")
def put_watch(body: WatchIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    changes = {f"watch.{k}": v for k, v in body.model_dump(exclude={"reason"}).items() if v is not None}
    g6 = changes.get("watch.gust_kmh_severity_6", runtime_config.get(db, "watch.gust_kmh_severity_6"))
    g8 = changes.get("watch.gust_kmh_severity_8", runtime_config.get(db, "watch.gust_kmh_severity_8"))
    if g6 >= g8:
        raise HTTPException(422, "The severity-8 gust threshold must be above the severity-6 threshold.")
    return _apply(db, request, a, changes, body.reason, False)


# ------------------------------------------------------------------ AI models
@api.get("/ai")
def get_ai(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    from app.llm import registry, router as llm
    secrets_ = {s.name: f"****{s.last4}" for s in db.scalars(select(SecretRow))}
    keys = {k: ("set in environment" if os.getenv(k) else secrets_.get(k, "not set"))
            for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "AZURE_OPENAI_API_KEY")}
    return {"status": llm.status(), "prompts": registry.catalogue(), "provider_keys": keys,
            "settings": {k: runtime_config.get(db, k) for k in runtime_config.REGISTRY if k.startswith("ai.")},
            "locked": {"ai.mode": bool(os.getenv("LLM_MODE"))},
            "temperatures": {"extraction": 0.0, "answers": 0.0, "drafts": float(os.getenv("LLM_TEMPERATURE_DRAFT", "0.3")),
                             "note": "Extraction and answer temperatures are locked at 0 (NFR-12)."}}


class AiPatch(BaseModel):
    mode: str | None = None
    models: dict[str, str] | None = None
    fallback_model: str | None = None
    monthly_budget_usd: float | None = None
    prompt_versions: dict[str, str] | None = None
    reason: str | None = None


@api.patch("/ai")
def patch_ai(body: AiPatch, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    changes: dict = {}
    if body.mode is not None:
        changes["ai.mode"] = body.mode
    for role, m in (body.models or {}).items():
        if f"ai.model.{role.upper()}" not in runtime_config.REGISTRY:
            raise HTTPException(422, f"Unknown role {role}.")
        if m and not re.fullmatch(r"[a-z_]+/[\w.:\-/]+", m):
            raise HTTPException(422, f"Model '{m}' must be in LiteLLM 'provider/model' form.")
        changes[f"ai.model.{role.upper()}"] = m
    if body.fallback_model is not None:
        changes["ai.fallback_model"] = body.fallback_model
    if body.monthly_budget_usd is not None:
        changes["ai.monthly_budget_usd"] = body.monthly_budget_usd
    if body.prompt_versions is not None:
        changes["ai.prompt_versions"] = body.prompt_versions
    out = _apply(db, request, a, changes, body.reason, False)
    return out


# ------------------------------------------------------------------ secrets test (never reveals, never calls an LLM provider)
_KEY_FORMATS = {"ANTHROPIC_API_KEY": r"sk-ant-[\w-]{20,}", "OPENAI_API_KEY": r"sk-[\w-]{20,}", "GEMINI_API_KEY": r"[\w-]{30,}",
                "AZURE_OPENAI_API_KEY": r"[\w-]{20,}", "TWILIO_AUTH_TOKEN": r"[0-9a-f]{32}", "NEWSAPI_KEY": r"[0-9a-f]{32}",
                "SAM_GOV_API_KEY": r"[\w-]{20,}"}


@api.post("/secrets/{name}/test")
def test_secret(name: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    val = read_secret(db, name) or os.getenv(name)
    if not val:
        return {"name": name, "ok": False, "message": "Not set."}
    masked = f"****{val[-4:]}"
    fmt = _KEY_FORMATS.get(name)
    ok = bool(re.fullmatch(fmt, val)) if fmt else len(val) >= 8
    msg = ("Format looks right. No call was made to the provider; the first real use confirms the key." if ok else
           "The value does not look like this kind of key.")
    db.add(AuditLog(actor=_actor(a, request), action="secret.test", target=name, before=None, after={"ok": ok}))
    db.commit()
    return {"name": name, "ok": ok, "value": masked, "message": msg, "provider_called": False}


# ------------------------------------------------------------------ integrations
@api.get("/integrations")
def admin_integrations(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    rows = []
    for i in db.scalars(select(Integration)):
        u = db.get(User, i.user_id)
        rows.append({"id": i.id, "user": u.email if u else i.user_id, "provider": i.provider, "status": i.status,
                     "cursor": bool(i.cursor), "folder": (i.config or {}).get("folder") or (i.config or {}).get("label")})
    return {"mailboxes": rows,
            "smtp": "configured" if os.getenv("SMTP_HOST") else "not configured (messages go to the outbox folder)",
            "twilio": "configured" if os.getenv("TWILIO_ACCOUNT_SID") else "not configured (messages go to the outbox folder)",
            "newsapi": {"key": "configured" if os.getenv("NEWSAPI_KEY") else "not set"},
            "registry_mode": os.getenv("REGISTRY_MODE", "mock"),
            "email_intake_mode": os.getenv("EMAIL_INTAKE_MODE", "off")}


@api.delete("/integrations/{iid}")
def admin_disconnect(iid: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    i = db.get(Integration, iid)
    if i is None:
        raise HTTPException(404, "Integration not found.")
    before = {"provider": i.provider, "status": i.status}
    i.status, i.config, i.cursor = "disconnected", None, None              # tokens wiped; pollers skip it
    db.add(AuditLog(actor=_actor(a, request), action="integration.disconnect", target=iid, before=before, after={"status": "disconnected"}))
    db.commit()
    return {"id": iid, "status": "disconnected"}


class TestIn(BaseModel):
    to: str | None = None


@api.post("/integrations/{kind}/test")
def admin_integration_test(kind: str, body: TestIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    from app.notify import service as notify
    text = "Procurement Desk test message from the admin console."
    if kind == "smtp":
        if not body.to or "@" not in body.to:
            raise HTTPException(422, "Give an email address to send the test to.")
        res = notify.send_email(body.to, "[TEST] Procurement Desk", text)
    elif kind in ("sms", "whatsapp"):
        if not body.to:
            raise HTTPException(422, "Give a phone number in +E.164 form.")
        res = notify.send_sms(body.to, "[TEST] " + text, whatsapp=kind == "whatsapp")
    elif kind == "call":
        if not body.to:
            raise HTTPException(422, "Give a phone number in +E.164 form.")
        res = notify.place_call(body.to, text)
    elif kind == "registry":
        res = {"registry_mode": os.getenv("REGISTRY_MODE", "mock"), "note": "Configuration only; no lookup is made from a test."}
    elif kind == "newsapi":
        res = {"configured": bool(os.getenv("NEWSAPI_KEY")), "note": "Configuration only; the next Global Watch poll uses it."}
    else:
        raise HTTPException(404, "Unknown integration.")
    db.add(AuditLog(actor=_actor(a, request), action="integration.test", target=kind, before=None, after={"to": body.to}))
    db.commit()
    return {"kind": kind, "result": res}


# ------------------------------------------------------------------ projects and data
def _owner_user(db: Session, pid: str) -> tuple[Project, User]:
    p = db.get(Project, pid)
    if p is None:
        raise HTTPException(404, "Project not found.")
    return p, db.get(User, p.created_by)


@api.get("/projects/{pid}/export")
def admin_export(pid: str, request: Request, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    from app.api.routes_core import export_project
    p, owner = _owner_user(db, pid)
    db.add(AuditLog(actor=_actor(a, request), action="project.export", target=p.name, before=None, after=None))
    db.commit()
    return export_project(pid, owner, db)


@api.delete("/projects/{pid}")
def admin_delete_project(pid: str, request: Request, confirm: str | None = None, a: Admin = Depends(writer),
                         db: Session = Depends(get_session)):
    p, owner = _owner_user(db, pid)
    if confirm != p.name:
        return {"preview": True, "impact": f"Deletes project '{p.name}' with all its packages, items, bids, documents and runs. "
                                           f"Repeat with ?confirm=<project name> to delete."}
    from app.api.routes_core import delete_project
    name = p.name
    db.add(AuditLog(actor=_actor(a, request), action="project.delete", target=name, before={"id": pid}, after=None))
    db.flush()
    delete_project(pid, owner, db)
    return {"deleted": pid}


# ------------------------------------------------------------------ analytics views + CSV export
def _since(days: int):
    return now() - timedelta(days=max(1, min(days, 3650)))


def _sessions(db: Session, days: int, country: str | None = None, device: str | None = None, browser: str | None = None,
              user_id: str | None = None) -> list[AnalyticsSession]:
    q = select(AnalyticsSession).where(AnalyticsSession.last_seen_at >= _since(days))
    for col, val in ((AnalyticsSession.country, country), (AnalyticsSession.device_type, device), (AnalyticsSession.browser, browser),
                     (AnalyticsSession.user_id, user_id)):
        if val:
            q = q.where(col == val)
    return list(db.scalars(q.order_by(AnalyticsSession.last_seen_at.desc()).limit(5000)))


def _count(rows, attr) -> dict:
    c: dict = defaultdict(int)
    for r in rows:
        c[getattr(r, attr) or "unknown"] += 1
    return dict(sorted(c.items(), key=lambda x: -x[1]))


@api.get("/analytics/sessions")
def a_sessions(days: int = 30, country: str | None = None, device: str | None = None, browser: str | None = None,
               user_id: str | None = None, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    rows = _sessions(db, days, country, device, browser, user_id)
    users = {u.id: u for u in db.scalars(select(User).where(User.id.in_({r.user_id for r in rows if r.user_id})))}
    return [{"id": r.id, "user": users[r.user_id].email if r.user_id in users else None, "actor_type": r.actor_type,
             "started_at": r.started_at, "last_seen_at": r.last_seen_at, "duration_s": r.duration_s, "pages": r.pages, "events": r.events,
             "entry_path": r.entry_path, "exit_path": r.exit_path, "country": r.country, "region": r.region, "city": r.city,
             "os": r.os, "os_version": r.os_version, "device_type": r.device_type, "device_brand": r.device_brand,
             "device_model": r.device_model, "browser": r.browser, "browser_version": r.browser_version, "screen": r.screen,
             "language": r.language, "theme": r.theme, "ip_trunc": r.ip_trunc} for r in rows]


@api.get("/analytics/geo")
def a_geo(days: int = 30, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    rows = _sessions(db, days)
    cities: dict = {}
    for r in rows:
        k = (r.country or "unknown", r.city or "unknown")
        c = cities.setdefault(k, {"country": k[0], "city": k[1], "sessions": 0, "lat": r.lat, "lon": r.lon})
        c["sessions"] += 1
    return {"by_country": _count(rows, "country"), "by_city": sorted(cities.values(), key=lambda x: -x["sessions"]),
            "note": None if any(r.country for r in rows) else "No GeoIP database installed: location shows 'unknown' (make geoip-update)."}


@api.get("/analytics/devices")
def a_devices(days: int = 30, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    rows = _sessions(db, days)
    return {"by_os": _count(rows, "os"), "by_device_type": _count(rows, "device_type"), "by_browser": _count(rows, "browser"),
            "by_theme": _count(rows, "theme"), "by_language": _count(rows, "language"), "by_screen": _count(rows, "screen")}


@api.get("/analytics/features")
def a_features(days: int = 30, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    since = _since(days)
    ev = list(db.scalars(select(UsageEvent).where(UsageEvent.at >= since, UsageEvent.method == "BEACON")))
    runs: dict = defaultdict(int)
    for r in db.scalars(select(AgentRun).where(AgentRun.started_at >= since)):
        runs[r.agent[:2]] += 1
    funnel = {
        "invited": db.scalar(select(func.count()).select_from(Invite).where(Invite.sent_at.is_not(None))),
        "submitted": db.scalar(select(func.count(func.distinct(Bid.vendor_name + Bid.package_id))).select_from(Bid)),
        "leveled": db.scalar(select(func.count()).select_from(Package).where(Package.status.in_(("awaiting_award", "awarded")))),
        "awarded": db.scalar(select(func.count()).select_from(Package).where(Package.status == "awarded")),
        "submittal_approved": db.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.agent.like("A4%"),
                                                                                         AgentRun.status == "ok")),
    }
    decisions = _count(list(db.scalars(select(Decision).where(Decision.created_at >= since))), "decision_type")
    return {"events": _count(ev, "name"), "runs_per_agent": dict(sorted(runs.items())), "decisions": decisions, "funnel": funnel}


@api.get("/analytics/vendors")
def a_vendors(days: int = 30, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    since = _since(days)
    ev = list(db.scalars(select(UsageEvent).where(UsageEvent.at >= since, UsageEvent.actor_type == "vendor")))
    per_vendor = []
    for inv in db.scalars(select(Invite)):
        pkg = db.get(Package, inv.package_id)
        per_vendor.append({"vendor": inv.vendor_name, "package": pkg.code if pkg else None, "status": inv.status,
                           "opened_at": inv.opened_at, "submitted_at": inv.submitted_at})
    return {"link_opens": sum(1 for e in ev if e.method == "GET"), "submissions": sum(1 for e in ev if e.method == "POST" and "/submit" in e.path),
            "by_city": _count(ev, "city"), "by_device": _count(ev, "device"), "by_browser": _count(ev, "browser"), "vendors": per_vendor}


VIEWS = {"sessions": a_sessions, "geo": a_geo, "devices": a_devices, "features": a_features, "vendors": a_vendors}


def _rows_for(view: dict | list) -> tuple[list[str], list[list]]:
    if isinstance(view, list):
        cols = list(view[0].keys()) if view else ["empty"]
        return cols, [[r.get(c) for c in cols] for r in view]
    rows = []
    for group, val in view.items():
        if isinstance(val, dict):
            rows += [[group, k, v if not isinstance(v, (dict, list)) else json.dumps(v, default=str)] for k, v in val.items()]
        elif isinstance(val, list):
            rows += [[group, json.dumps(x, default=str), ""] for x in val]
        else:
            rows.append([group, "", val])
    return ["group", "key", "value"], rows


@api.get("/analytics/export-view")
def a_export(view: str = "sessions", days: int = 30, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    """CSV export for every analytics view (22.5). `GET /admin/analytics/export` (no view) keeps exporting raw events."""
    if view not in VIEWS:
        raise HTTPException(422, f"view must be one of: {', '.join(VIEWS)}")
    data = VIEWS[view](days=days, a=a, db=db)
    cols, rows = _rows_for(data)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    w.writerows(rows)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename=analytics_{view}.csv"})


# ------------------------------------------------------------------ maintenance + revert to version
class MaintIn(BaseModel):
    on: bool
    message: str | None = None
    reason: str | None = None


@api.post("/maintenance")
def maintenance(body: MaintIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    changes = {"maintenance.on": body.on}
    if body.message:
        changes["maintenance.message"] = body.message
    return _apply(db, request, a, changes, body.reason, False)


class RevertIn(BaseModel):
    to_version: int
    reason: str | None = None


@api.get("/config/{key}/history")
def config_history(key: str, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    return [{"version": h.version, "old_value": h.old_value, "new_value": h.new_value, "changed_by": h.changed_by_name, "reason": h.reason,
             "at": h.changed_at} for h in db.scalars(select(ConfigHistory).where(ConfigHistory.key == key).order_by(ConfigHistory.version.desc()))]


@api.post("/config/{key}/revert")
def revert_to_version(key: str, body: RevertIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    h = db.scalar(select(ConfigHistory).where(ConfigHistory.key == key, ConfigHistory.version == body.to_version))
    if h is None:
        raise HTTPException(404, f"{key} has no version {body.to_version}.")
    log = _set(db, request, a, key, h.new_value, body.reason or f"revert to version {body.to_version}")
    log.action = "config.revert"
    db.commit()
    return {"key": key, "value": runtime_config.get(db, key), "reverted_to": body.to_version, "audit_id": log.id}
