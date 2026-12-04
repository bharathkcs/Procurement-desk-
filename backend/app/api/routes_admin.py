"""Admin console API (spec 22). Reached only through the secret URL; everything under
/api/v1/admin needs the signed `pd_admin` cookie; read-only sessions get 403 on writes."""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import os
import secrets
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import runtime_config
from app.analytics import client_ip, parse_ua, truncate_ip
from app.config import REPO_ROOT, get_settings
from app.db import get_session
from app.ml.train import MODELS, TRAINERS
from app.models import (AdminAccess, AgentRun, Alert, AskMessage, AuditLog, ConfigEntry, Decision, Integration, Item, Project,
                        SecretRow, UsageEvent, User, now)

router = APIRouter()
api = APIRouter(prefix="/api/v1/admin")
NOT_FOUND_HTML = "<!doctype html><html><head><title>Not found</title></head><body><h1>Page not found</h1></body></html>"
ADMIN_COOKIE = "pd_admin"


class _State:
    """Token hashes live only in the running process (22.1). Rotation replaces them."""

    def __init__(self):
        full = os.getenv("ADMIN_URL_TOKEN") or secrets.token_urlsafe(32)
        if not os.getenv("ADMIN_URL_TOKEN"):
            path = REPO_ROOT / "data" / "admin_url.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                full = path.read_text().strip().rsplit("/", 1)[-1]
            else:
                path.write_text(f"/{os.getenv('ADMIN_PATH_PREFIX', 'console')}/{full}\n")      # shown once to the operator
        self.full_hash = hashlib.sha256(full.encode()).hexdigest()
        view = os.getenv("ADMIN_VIEW_TOKEN")
        self.view_hash = hashlib.sha256(view.encode()).hexdigest() if view else None
        self.generation = 0                 # bump to end all admin sessions
        self.fails: dict[str, list[float]] = defaultdict(list)


STATE = _State()
PREFIX = os.getenv("ADMIN_PATH_PREFIX", "console")
MAX_FAILS = int(os.getenv("ADMIN_MAX_FAILED_ATTEMPTS", "10"))
SESSION_H = int(os.getenv("ADMIN_SESSION_HOURS", "12"))
SEC_HEADERS = {"Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex", "Cache-Control": "no-store"}


def _signer():
    return URLSafeTimedSerializer(get_settings().session_secret, salt="pd_admin")


def not_found() -> HTMLResponse:
    """Byte-identical to the product's 404 page (AC-AD-01)."""
    return HTMLResponse(NOT_FOUND_HTML, status_code=404)


def _log_access(db: Session, request: Request, outcome: str) -> None:
    ua = parse_ua(request.headers.get("user-agent", ""))
    db.add(AdminAccess(path_redacted=f"/{PREFIX}/***", outcome=outcome, ip_trunc=truncate_ip(client_ip(request)), os=ua["os"],
                       browser=ua["browser"]))
    db.commit()


def _record_admin_session(db: Session, request: Request, name: str | None, read_only: bool) -> None:
    """admin_sessions row (22.2): who opened the console, from where, on what device. Best effort."""
    try:
        from app.analytics import geo, parse_ua
        from app.models import AdminSession
        ip = client_ip(request)
        ua, g = parse_ua(request.headers.get("user-agent", "")), geo(ip)
        db.add(AdminSession(actor_name=name, ip_trunc=truncate_ip(ip), city=g.get("city"), country=g.get("country"), os=ua["os"],
                            browser=ua["browser"], device_type=ua["device"], read_only=read_only,
                            expires_at=now() + timedelta(hours=SESSION_H)))
        db.commit()
    except Exception:
        db.rollback()


@router.get(f"/{PREFIX}/{{token}}", include_in_schema=False)
def open_console(token: str, request: Request, db: Session = Depends(get_session)):
    ip = client_ip(request)
    allow = os.getenv("ADMIN_IP_ALLOWLIST")
    if allow:
        import ipaddress
        if not any(ipaddress.ip_address(ip) in ipaddress.ip_network(c.strip(), strict=False) for c in allow.split(",") if c.strip()):
            _log_access(db, request, "allowlist_denied")
            return not_found()
    window = [t for t in STATE.fails[ip] if t > time.time() - 3600]
    STATE.fails[ip] = window
    if len(window) >= MAX_FAILS:
        _log_access(db, request, "blocked_ip")
        return not_found()
    h = hashlib.sha256(token.encode()).hexdigest()
    read_only = None
    if hmac.compare_digest(h, STATE.full_hash):
        read_only = False
    elif STATE.view_hash and hmac.compare_digest(h, STATE.view_hash):
        read_only = True
    if read_only is None:
        STATE.fails[ip].append(time.time())
        _log_access(db, request, "bad_token")
        return not_found()
    _log_access(db, request, "ok")
    _record_admin_session(db, request, None, read_only)
    resp = HTMLResponse((REPO_ROOT / "frontend" / "admin.html").read_text(), headers=SEC_HEADERS)
    resp.set_cookie(ADMIN_COOKIE, _signer().dumps({"ro": read_only, "gen": STATE.generation, "name": None}),
                    max_age=SESSION_H * 3600, httponly=True, samesite="strict", secure=request.url.scheme == "https", path="/")
    return resp


class Admin(BaseModel):
    read_only: bool
    name: str | None


def admin(pd_admin: str | None = Cookie(default=None)) -> Admin:
    if not pd_admin:
        raise HTTPException(404, "Not found")
    try:
        d = _signer().loads(pd_admin, max_age=SESSION_H * 3600)
    except BadSignature:
        raise HTTPException(404, "Not found")
    if d.get("gen") != STATE.generation:
        raise HTTPException(404, "Not found")
    return Admin(read_only=d["ro"], name=d.get("name"))


def writer(a: Admin = Depends(admin)) -> Admin:
    if a.read_only:
        raise HTTPException(403, "This console session is read-only.")              # AC-AD-09
    return a


def _actor(a: Admin, request: Request) -> str:
    return f"{a.name or 'admin (no name)'} @ {truncate_ip(client_ip(request))}"


class NameIn(BaseModel):
    name: str


@api.post("/session/name")
def session_name(body: NameIn, request: Request, response: Response, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    _record_admin_session(db, request, body.name.strip()[:80], a.read_only)
    response.set_cookie(ADMIN_COOKIE, _signer().dumps({"ro": a.read_only, "gen": STATE.generation, "name": body.name.strip()[:80]}),
                        max_age=SESSION_H * 3600, httponly=True, samesite="strict", path="/")
    return {"name": body.name, "read_only": a.read_only}


@api.get("/whoami")
def whoami(a: Admin = Depends(admin)):
    return a.model_dump()


# ------------------------------------------------------------------ overview
def _llm_cost() -> float:
    try:
        from app.llm.router import month_to_date_cost
        return round(float(month_to_date_cost()), 4)
    except Exception:
        return 0.0


@api.get("/overview")
def overview(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    day = now() - timedelta(days=1)
    return {"active_users_today": db.scalar(select(func.count()).select_from(User).where(User.last_seen_at >= day)),
            "users": db.scalar(select(func.count()).select_from(User)),
            "projects": db.scalar(select(func.count()).select_from(Project)),
            "runs_today": db.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.started_at >= day)),
            "failed_runs_today": db.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.started_at >= day, AgentRun.status == "failed")),
            "open_alerts": db.scalar(select(func.count()).select_from(Alert).where(Alert.status == "open")),
            "ask_questions": db.scalar(select(func.count()).select_from(AskMessage)),
            "pending_decisions": db.scalar(select(func.count()).select_from(Decision).where(Decision.status == "pending")),
            "llm_cost_usd": _llm_cost(),
            "recent_changes": audit(a, db)[:10]}


# ------------------------------------------------------------------ config
@api.get("/config/registry")
def registry(a: Admin = Depends(admin)):
    return [{"key": s.key, "type": s.type, "default": s.default, "category": s.category, "description": s.description, "min": s.min,
             "max": s.max, "options": s.options, "locked": bool(s.locked_env and os.getenv(s.locked_env))}
            for s in runtime_config.REGISTRY.values()]


@api.get("/config")
def config(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    return {k: runtime_config.get(db, k) for k in runtime_config.REGISTRY}


class SetIn(BaseModel):
    value: object
    reason: str | None = None


@api.put("/config/{key}")
def set_config(key: str, body: SetIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    try:
        log = runtime_config.set_value(db, key, body.value, _actor(a, request), body.reason, truncate_ip(client_ip(request)))
    except runtime_config.ConfigError as e:
        raise HTTPException(422, str(e))                                              # AC-AD-06
    db.commit()
    return {"key": key, "value": runtime_config.get(db, key), "audit_id": log.id, "message": "Live in a few seconds."}


def impact(db: Session, key: str, value) -> str:
    if key.startswith("agents.") and key.endswith(".mode") and value in ("disabled", "paused"):
        code = key.split(".")[1]
        n_items = db.scalar(select(func.count()).select_from(Item))
        dep = {"A6": f"{n_items} item(s) lose disruption inputs", "A5": "risk falls back to quote-only ranges",
               "A2": "vendors shown as 'not checked'", "A3": "bids listed without leveling"}.get(code, "its cards are hidden")
        users = db.scalar(select(func.count()).select_from(User))
        return f"Hides {runtime_config.AGENTS[code]} for {users} user(s); {dep}."
    return "No other features are affected."


@api.post("/config/{key}/preview")
def preview(key: str, body: SetIn, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    try:
        runtime_config.validate(key, body.value)
    except runtime_config.ConfigError as e:
        raise HTTPException(422, str(e))
    return {"impact": impact(db, key, body.value)}


@api.get("/agents")
def agents(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    return [{"code": c, "name": n, "mode": runtime_config.agent_mode(db, c),
             "settings": {k: runtime_config.get(db, k) for k in runtime_config.REGISTRY if k.startswith(f"agents.{c}.") and not k.endswith(".mode")}}
            for c, n in runtime_config.AGENTS.items()]


@api.get("/features")
def features(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    return {k.split(".", 1)[1]: runtime_config.get(db, k) for k in runtime_config.REGISTRY if k.startswith("features.")}


# ------------------------------------------------------------------ audit + revert
@api.get("/audit")
def audit(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    return [{"id": l.id, "actor": l.actor, "action": l.action, "target": l.target, "before": l.before, "after": l.after,
             "reverted_by": l.reverted_by, "at": l.at} for l in db.scalars(select(AuditLog).order_by(AuditLog.at.desc()).limit(200))]


@api.post("/audit/{audit_id}/revert")
def revert(audit_id: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    log = db.get(AuditLog, audit_id)
    if log is None or log.action != "config.set":
        raise HTTPException(404, "No revertible change with that id.")
    new = runtime_config.set_value(db, log.target, log.before, _actor(a, request), reason=f"revert of {audit_id}")
    new.action = "config.revert"
    log.reverted_by = new.id
    db.commit()
    return {"key": log.target, "value": log.before, "audit_id": new.id}


@api.get("/access-log")
def access_log(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    return [{"path": r.path_redacted, "outcome": r.outcome, "ip": r.ip_trunc, "os": r.os, "browser": r.browser, "at": r.at}
            for r in db.scalars(select(AdminAccess).order_by(AdminAccess.at.desc()).limit(200))]


# ------------------------------------------------------------------ secrets (AC-AD-07)
def _fernet() -> Fernet:
    key = os.getenv("TOKEN_ENCRYPTION_KEY") or base64.urlsafe_b64encode(hashlib.sha256(get_settings().session_secret.encode()).digest())
    return Fernet(key)


class SecretIn(BaseModel):
    value: str


@api.put("/secrets/{name}")
def put_secret(name: str, body: SecretIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    row = db.get(SecretRow, name) or SecretRow(name=name, ciphertext="", last4="")
    row.ciphertext, row.last4, row.updated_at = _fernet().encrypt(body.value.encode()).decode(), body.value[-4:], now()
    db.merge(row)
    db.add(AuditLog(actor=_actor(a, request), action="secret.set", target=name, before=None, after=f"****{body.value[-4:]}"))
    db.commit()
    return {"name": name, "value": f"****{row.last4}"}


@api.get("/secrets")
def list_secrets(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    return [{"name": s.name, "value": f"****{s.last4}", "updated_at": s.updated_at} for s in db.scalars(select(SecretRow))]


def read_secret(db: Session, name: str) -> str | None:
    row = db.get(SecretRow, name)
    return _fernet().decrypt(row.ciphertext.encode()).decode() if row else None


# ------------------------------------------------------------------ ML models (AC-AD-10)
@api.get("/ml-models")
def ml_models(a: Admin = Depends(admin)):
    return [json.loads(p.read_text()) for p in sorted(MODELS.glob("*/model_card.json"))]


class ActiveIn(BaseModel):
    active: bool


@api.patch("/ml-models/{name}")
def set_model_active(name: str, body: ActiveIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    p = MODELS / name / "model_card.json"
    if not p.exists():
        raise HTTPException(404, "Model not found.")
    card = json.loads(p.read_text())
    if body.active and not card.get("passed_gate"):
        raise HTTPException(422, "This model failed its acceptance gate and cannot be activated.")
    before = card["active"]
    card["active"] = body.active
    p.write_text(json.dumps(card, indent=2))
    db.add(AuditLog(actor=_actor(a, request), action="model.activate", target=name, before=before, after=body.active))
    db.commit()
    return card


@api.post("/ml-models/{name}/retrain")
def retrain(name: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    if name not in TRAINERS:
        raise HTTPException(404, "Model not found.")
    card = TRAINERS[name]()
    db.add(AuditLog(actor=_actor(a, request), action="model.retrain", target=name, before=None, after=card["metrics"]))
    db.commit()
    return card


# ------------------------------------------------------------------ users + projects
@api.get("/users")
def users(q: str | None = None, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    stmt = select(User)
    if q:
        stmt = stmt.where(User.email.contains(q.lower()) | User.name.contains(q))
    return [{"id": u.id, "name": u.name, "email": u.email, "status": u.status, "last_seen_at": u.last_seen_at, "created_at": u.created_at}
            for u in db.scalars(stmt)]


class BlockIn(BaseModel):
    reason: str | None = None


def _user(db, uid) -> User:
    u = db.get(User, uid)
    if u is None:
        raise HTTPException(404, "User not found.")
    return u


@api.post("/users/{uid}/block")
def block(uid: str, body: BlockIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    u = _user(db, uid)
    u.status, u.blocked_reason, u.session_epoch = "blocked", body.reason, u.session_epoch + 1
    db.add(AuditLog(actor=_actor(a, request), action="user.block", target=u.email, before="active", after=body.reason or "blocked"))
    db.commit()
    return {"id": u.id, "status": u.status}


@api.post("/users/{uid}/unblock")
def unblock(uid: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    u = _user(db, uid)
    u.status, u.blocked_reason = "active", None
    db.add(AuditLog(actor=_actor(a, request), action="user.unblock", target=u.email, before="blocked", after="active"))
    db.commit()
    return {"id": u.id, "status": u.status}


@api.post("/users/{uid}/signout")
def signout(uid: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    u = _user(db, uid)
    u.session_epoch += 1
    db.add(AuditLog(actor=_actor(a, request), action="user.signout", target=u.email, before=None, after=None))
    db.commit()
    return {"id": u.id, "signed_out": True}


@api.delete("/users/{uid}")
def delete_user(uid: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    u = _user(db, uid)
    email = u.email
    u.status, u.name, u.email, u.phone, u.session_epoch = "deleted", "Deleted user", f"deleted-{u.id}@invalid", None, u.session_epoch + 1
    db.add(AuditLog(actor=_actor(a, request), action="user.delete", target=email, before=None, after="anonymised"))
    db.commit()
    return {"id": u.id, "status": "deleted"}


@api.get("/projects")
def projects(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    return [{"id": p.id, "name": p.name, "owner": db.get(User, p.created_by).email, "archived": p.archived, "is_demo": p.is_demo,
             "created_at": p.created_at} for p in db.scalars(select(Project))]


@api.post("/projects/{pid}/archive")
def archive(pid: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    p = db.get(Project, pid) or (_ for _ in ()).throw(HTTPException(404, "Project not found."))
    p.archived = True
    db.add(AuditLog(actor=_actor(a, request), action="project.archive", target=p.name, before=False, after=True))
    db.commit()
    return {"id": p.id, "archived": True}


@api.post("/projects/{pid}/restore")
def restore(pid: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    p = db.get(Project, pid) or (_ for _ in ()).throw(HTTPException(404, "Project not found."))
    p.archived = False
    db.add(AuditLog(actor=_actor(a, request), action="project.restore", target=p.name, before=True, after=False))
    db.commit()
    return {"id": p.id, "archived": False}


# ------------------------------------------------------------------ analytics
@api.get("/analytics/summary")
def analytics_summary(days: int = 30, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    since = now() - timedelta(days=days)
    ev = list(db.scalars(select(UsageEvent).where(UsageEvent.at >= since)))

    def count(attr):
        c: dict = defaultdict(int)
        for e in ev:
            c[getattr(e, attr) or "unknown"] += 1
        return dict(sorted(c.items(), key=lambda x: -x[1]))
    live = {e.user_id for e in ev if e.at.replace(tzinfo=timezone.utc) >= now() - timedelta(minutes=5) and e.user_id}
    return {"events": len(ev), "users": len({e.user_id for e in ev if e.user_id}), "live_now": len(live),
            "by_os": count("os"), "by_device": count("device"), "by_browser": count("browser"), "by_country": count("country"),
            "by_city": count("city"), "by_event": count("name"), "by_actor": count("actor_type"),
            "geoip": "enabled" if (REPO_ROOT / os.getenv("GEOIP_DB_PATH", "data/geoip/GeoLite2-City.mmdb")).exists()
            else "no GeoIP database installed (location shows 'unknown')"}


@api.get("/analytics/export")
def analytics_export(view: str | None = None, days: int = 30, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    if view and view != "events":                                     # ?view=sessions|geo|devices|features|vendors (22.5)
        from app.api.routes_admin_ext import a_export
        return a_export(view=view, days=days, a=a, db=db)
    buf = io.StringIO()
    w = csv.writer(buf)
    cols = ["at", "user_id", "actor_type", "name", "method", "path", "status", "country", "city", "ip_trunc", "os", "device", "browser", "latency_ms"]
    w.writerow(cols)
    for e in db.scalars(select(UsageEvent).order_by(UsageEvent.at.desc()).limit(50000)):
        w.writerow([getattr(e, c) for c in cols])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=usage.csv"})


# ------------------------------------------------------------------ health + maintenance
@api.get("/health")
def health(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    from app.conductor.workflow import STEP_LOG
    hour = now() - timedelta(hours=1)
    ev = list(db.scalars(select(UsageEvent).where(UsageEvent.at >= hour)))
    lat = sorted(e.latency_ms for e in ev)
    return {"database": "ok", "storage": __import__("app.storage", fromlist=["storage"]).storage().health(),
            "requests_last_hour": len(ev), "error_rate": round(sum(e.status >= 500 for e in ev) / len(ev), 4) if ev else 0.0,
            "p95_latency_ms": lat[int(0.95 * (len(lat) - 1))] if lat else None,
            "failed_runs": [{"id": r.id, "agent": r.agent, "subject": r.subject_key, "at": r.started_at}
                            for r in db.scalars(select(AgentRun).where(AgentRun.status == "failed").limit(50))],
            "recent_conductor_steps": STEP_LOG[-20:]}


@api.get("/config/export")
def config_export(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    return {r.key: r.value for r in db.scalars(select(ConfigEntry))}


@api.post("/config/import")
def config_import(body: dict, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    errors = {}
    for k, v in body.items():
        try:
            runtime_config.validate(k, v)
        except runtime_config.ConfigError as e:
            errors[k] = str(e)
    if errors:
        raise HTTPException(422, {"errors": errors})
    for k, v in body.items():
        runtime_config.set_value(db, k, v, _actor(a, request), reason="config import")
    db.commit()
    return {"imported": len(body)}


@api.post("/cache/flush")
def flush(a: Admin = Depends(writer)):
    runtime_config.reset_cache()
    return {"flushed": True}


@api.post("/rotate-url")
def rotate(request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    tok = secrets.token_urlsafe(32)
    STATE.full_hash = hashlib.sha256(tok.encode()).hexdigest()
    STATE.generation += 1                                   # every admin session ends
    db.add(AuditLog(actor=_actor(a, request), action="url.rotate", target="admin_url", before=None, after="rotated"))
    db.commit()
    (REPO_ROOT / "data" / "admin_url.txt").write_text(f"/{PREFIX}/{tok}\n")
    return {"new_url": f"/{PREFIX}/{tok}", "note": "Shown once. All admin sessions have ended."}


# ------------------------------------------------------------------ content strings (per language)
@api.get("/content/strings")
def content_strings(lang: str = "ta", a: Admin = Depends(admin), db: Session = Depends(get_session)):
    from app.api.routes_agents import _I18N_DIR
    from app.models import ContentString
    en = json.loads((_I18N_DIR / "en.json").read_text(encoding="utf-8"))
    built = json.loads((_I18N_DIR / f"{lang}.json").read_text(encoding="utf-8")) if (_I18N_DIR / f"{lang}.json").exists() else {}
    over = {r.key: r.text for r in db.scalars(select(ContentString).where(ContentString.language == lang))}
    return [{"key": k, "english": k, "default": built.get(k, k), "override": over.get(k)} for k in en]


class StringIn(BaseModel):
    key: str
    lang: str
    text: str | None          # None = reset to built-in default


@api.put("/content/strings")
def put_string(body: StringIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    from app.conductor import events
    from app.models import ContentString
    if body.lang not in ("en", "ta", "hi"):
        raise HTTPException(422, "Language must be en, ta or hi.")
    row = db.scalar(select(ContentString).where(ContentString.key == body.key, ContentString.language == body.lang))
    before = row.text if row else None
    if body.text is None:
        if row:
            db.delete(row)
    else:
        if row is None:
            row = ContentString(key=body.key, language=body.lang, text=body.text)
            db.add(row)
        row.text, row.updated_by, row.updated_at = body.text, _actor(a, request), now()
    db.add(AuditLog(actor=_actor(a, request), action="content.edit", target=f"{body.lang}:{body.key}", before=before, after=body.text))
    db.commit()
    events.publish("config.changed", {"keys": [f"i18n.{body.lang}"]})
    return {"key": body.key, "lang": body.lang, "text": body.text}


# ------------------------------------------------------------------ templates
TEMPLATE_NAMES = ["invite_v1", "reminder_v1", "receipt_v1", "clarification_v1", "alert_v1", "alert_sms_v1"]


@api.get("/templates")
def templates(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    return [{"name": n, "subject": runtime_config.get(db, f"templates.{n}.subject"), "body": runtime_config.get(db, f"templates.{n}.body"),
             "variables": sorted(runtime_config._TV[n])} for n in TEMPLATE_NAMES]


class TemplateIn(BaseModel):
    subject: str | None = None
    body: str


@api.post("/templates/{name}/preview")
def preview_template(name: str, body: TemplateIn, a: Admin = Depends(admin)):
    if name not in TEMPLATE_NAMES:
        raise HTTPException(404, "Template not found.")
    for part, val in (("subject", body.subject), ("body", body.body)):
        if val is not None and f"templates.{name}.{part}" in runtime_config.REGISTRY:
            try:
                runtime_config.validate(f"templates.{name}.{part}", val)
            except runtime_config.ConfigError as e:
                raise HTTPException(422, str(e))
    return {"subject": (body.subject or "").format(**runtime_config.SAMPLE), "body": body.body.format(**runtime_config.SAMPLE)}


class TestSendIn(BaseModel):
    to: str


@api.post("/templates/{name}/test")
def test_template(name: str, body: TestSendIn, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    from app.notify import service as notify
    if name not in TEMPLATE_NAMES:
        raise HTTPException(404, "Template not found.")
    subj, text = runtime_config.render_template(db, name, runtime_config.SAMPLE)
    if "@" in body.to:
        return notify.send_email(body.to, "[TEST] " + subj, text)
    return notify.send_sms(body.to, "[TEST] " + text)


# ------------------------------------------------------------------ announcements
class AnnIn(BaseModel):
    text: str
    tone: str = "info"
    project_id: str | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    active: bool = True


@api.get("/announcements")
def list_ann(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    from app.models import Announcement
    return [{c.name: getattr(x, c.name) for c in Announcement.__table__.columns} for x in db.scalars(select(Announcement))]


@api.post("/announcements")
def create_ann(body: AnnIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    from app.conductor import events
    from app.models import Announcement
    if body.tone not in ("info", "warning", "critical"):
        raise HTTPException(422, "Tone must be info, warning or critical.")
    if body.starts_at and body.ends_at and body.ends_at <= body.starts_at:
        raise HTTPException(422, "End must be after start.")
    x = Announcement(**body.model_dump())
    db.add(x)
    db.add(AuditLog(actor=_actor(a, request), action="announcement.create", target=body.text[:80], before=None, after=body.model_dump(mode="json")))
    db.commit()
    events.publish("config.changed", {"keys": ["announcements"]})
    return {"id": x.id}


@api.patch("/announcements/{aid}")
def patch_ann(aid: str, body: AnnIn, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    from app.conductor import events
    from app.models import Announcement
    x = db.get(Announcement, aid) or (_ for _ in ()).throw(HTTPException(404, "Not found."))
    for k, v in body.model_dump().items():
        setattr(x, k, v)
    db.add(AuditLog(actor=_actor(a, request), action="announcement.edit", target=aid, before=None, after=body.model_dump(mode="json")))
    db.commit()
    events.publish("config.changed", {"keys": ["announcements"]})
    return {"id": aid}


@api.delete("/announcements/{aid}")
def delete_ann(aid: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    from app.conductor import events
    from app.models import Announcement
    x = db.get(Announcement, aid)
    if x:
        db.delete(x)
        db.add(AuditLog(actor=_actor(a, request), action="announcement.delete", target=aid, before=x.text, after=None))
        db.commit()
    events.publish("config.changed", {"keys": ["announcements"]})
    return {"deleted": aid}


# ------------------------------------------------------------------ places (geo points, lanes)
@api.get("/places")
def places(a: Admin = Depends(admin)):
    from app.config import load_yaml
    return {"geo_points": load_yaml("geo_points.yaml")["points"], "lanes": load_yaml("lanes.yaml")["lanes"]}


# ------------------------------------------------------------------ live now + people
@api.get("/analytics/live")
def live(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    since = now() - timedelta(minutes=5)
    last: dict = {}
    for e in db.scalars(select(UsageEvent).where(UsageEvent.at >= since, UsageEvent.user_id.is_not(None)).order_by(UsageEvent.at)):
        last[e.user_id] = e
    out = []
    for uid, e in last.items():
        u = db.get(User, uid)
        out.append({"user": u.name if u else uid, "email": u.email if u else None, "path": e.path, "city": e.city, "country": e.country,
                    "os": e.os, "device": e.device, "browser": e.browser, "at": e.at})
    return out


@api.get("/analytics/people")
def people(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    agg: dict = {}
    for e in db.scalars(select(UsageEvent).where(UsageEvent.user_id.is_not(None))):
        r = agg.setdefault(e.user_id, {"requests": 0, "last_seen": e.at, "paths": defaultdict(int), "city": e.city, "device": e.device, "browser": e.browser})
        r["requests"] += 1
        r["paths"][e.path] += 1
        if e.at >= r["last_seen"]:
            r["last_seen"], r["city"], r["device"], r["browser"] = e.at, e.city, e.device, e.browser
    out = []
    for uid, r in agg.items():
        u = db.get(User, uid)
        out.append({"id": uid, "name": u.name if u else uid, "email": u.email if u else None, "requests": r["requests"], "last_seen": r["last_seen"],
                    "city": r["city"], "device": r["device"], "browser": r["browser"],
                    "top_paths": [p for p, _ in sorted(r["paths"].items(), key=lambda x: -x[1])[:3]]})
    return sorted(out, key=lambda x: x["last_seen"], reverse=True)


@api.get("/analytics/people/{uid}")
def person_timeline(uid: str, a: Admin = Depends(admin), db: Session = Depends(get_session)):
    return [{"at": e.at, "name": e.name, "method": e.method, "path": e.path, "status": e.status, "city": e.city, "device": e.device}
            for e in db.scalars(select(UsageEvent).where(UsageEvent.user_id == uid).order_by(UsageEvent.at.desc()).limit(300))]


@api.get("/jobs/failed")
def failed_jobs(a: Admin = Depends(admin), db: Session = Depends(get_session)):
    from app.models import OutboxEvent
    return [{"id": e.id, "event": e.event, "project_id": e.project_id, "attempts": e.attempts, "error": (e.error or "").splitlines()[0],
             "at": e.created_at} for e in db.scalars(select(OutboxEvent).where(OutboxEvent.status == "failed"))]


@api.post("/jobs/{event_id}/retry")
def retry_job(event_id: str, request: Request, a: Admin = Depends(writer), db: Session = Depends(get_session)):
    from app.conductor.outbox import process
    from app.models import OutboxEvent
    e = db.get(OutboxEvent, event_id) or (_ for _ in ()).throw(HTTPException(404, "Not found."))
    e.status, e.attempts = "pending", 0
    db.flush()
    st = process(db, e.id)
    db.add(AuditLog(actor=_actor(a, request), action="job.retry", target=f"{e.event}:{e.id}", before="failed", after=st))
    db.commit()
    return {"id": e.id, "status": st}


from app.api import routes_admin_ext  # noqa: E402,F401  remaining 22.7 routes, registered on `api`
