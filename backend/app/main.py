from __future__ import annotations

import asyncio
import re
import logging
import os
import time
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import runtime_config
from app.analytics import client_ip, geo, parse_ua, redact, truncate_ip
from app.api import routes_admin, routes_agents, routes_core, routes_corrections, routes_items, routes_packages
from app.config import REPO_ROOT
from app.db import get_engine, init_db
from app.models import UsageEvent

log = logging.getLogger("pdesk")


class JsonLog(logging.Formatter):
    """NFR-09: one JSON object per line, with request_id / run_id when present."""

    def format(self, r):
        import json as _j
        d = {"ts": self.formatTime(r, "%Y-%m-%dT%H:%M:%S"), "level": r.levelname, "logger": r.name, "msg": redact(r.getMessage())}
        for k in ("request_id", "run_id", "method", "path", "status", "ms", "user_id"):
            if hasattr(r, k):
                d[k] = getattr(r, k)
        return _j.dumps(d)


if os.getenv("LOG_FORMAT", "json") == "json":
    _h = logging.StreamHandler()
    _h.setFormatter(JsonLog())
    logging.getLogger("pdesk").handlers = [_h]
    logging.getLogger("pdesk").setLevel(logging.INFO)
    logging.getLogger("pdesk").propagate = False
reqlog = logging.getLogger("pdesk.request")
FRONTEND = REPO_ROOT / "frontend"
# Next.js static export (web/, `make web-build`). Falls back to the plain-JS SPA in frontend/ when not built or UI=legacy.
WEB_OUT = Path(os.getenv("WEB_OUT", str(REPO_ROOT / "web" / "out")))
USE_WEB = (WEB_OUT / "index.html").exists() and os.getenv("UI", "next") != "legacy"


class _RedactAccessLog(logging.Filter):
    """AC-AD-02: uvicorn access logs never show the admin token."""

    def filter(self, record):
        record.args = tuple(redact(a) if isinstance(a, str) else a for a in (record.args or ()))
        return True


logging.getLogger("uvicorn.access").addFilter(_RedactAccessLog())


_last_mail = 0.0


def poll_mail(db) -> None:
    """A1 email pipeline: poll connected IMAP mailboxes (read-only) every agents.A1.poll_seconds."""
    global _last_mail
    if time.time() - _last_mail < int(runtime_config.get(db, "agents.A1.poll_seconds")) or runtime_config.agent_mode(db, "A1") != "enabled" \
            or not runtime_config.get(db, "features.email_intake"):
        return
    _last_mail = time.time()
    poll_mailboxes(db)


def poll_mailboxes(db) -> int:
    """One pass over every connected mailbox (IMAP, Gmail, Outlook). Returns messages processed."""
    from app.agents.a1_intake import oauth
    from app.agents.a1_intake.mail_providers import GmailProvider, GraphProvider, IMAPProvider
    from app.api.routes_items import _IMAP_SECRETS, process_email
    from app.models import Integration, Project
    total = 0
    for integ in db.query(Integration).filter(Integration.status == "connected").all():
        try:
            if integ.provider == "imap":
                pw = _IMAP_SECRETS.get(integ.user_id)
                if not pw:
                    continue
                msgs, cursor = IMAPProvider(integ.config["host"], integ.config["user"], pw, integ.config.get("folder", "INBOX")).fetch_since(int(integ.cursor or 0))
            else:
                tok, cfg = oauth.access_token(integ.provider, integ.config)
                if cfg is not integ.config:
                    integ.config = cfg                                   # refreshed token, stored encrypted
                prov = GmailProvider(tok) if integ.provider == "gmail" else GraphProvider(tok)
                msgs, cursor = prov.fetch_since(integ.cursor)
        except Exception as e:
            log.warning("mail poll failed for %s: %s", integ.provider, e)
            integ.status = "error" if "reconnect" in str(e) else integ.status
            db.commit()
            continue
        projects = db.query(Project).filter(Project.created_by == integ.user_id, Project.archived.is_(False)).all()
        for m in msgs:
            for p in projects:                                   # first project with an open matching package wins
                out = process_email(db, p, {**m, "provider": integ.provider}, m["attachments"])
                if out.get("status") == "matched":
                    break
            total += 1
        integ.cursor = str(cursor) if cursor is not None else integ.cursor
        db.commit()
    return total


async def scheduler():
    """Beat (spec 8.4): deadlines every minute, Global Watch every A6 poll interval, risk refresh daily at 06:00."""
    from app.conductor import workflow
    from app.models import Project
    last_watch, last_daily = 0.0, None
    Session = sessionmaker(get_engine(), expire_on_commit=False)
    while True:
        try:
            with Session() as db:
                workflow.tick(db)
                if time.time() - last_watch >= 60 * int(runtime_config.get(db, "agents.A6.poll_minutes")):
                    for p in db.query(Project).filter(Project.archived.is_(False)).all():
                        workflow.on_watch_poll(db, p)
                    db.commit()
                    last_watch = time.time()
                poll_mail(db)
                lt = time.localtime()
                if lt.tm_hour == 6 and last_daily != lt.tm_yday:
                    workflow.daily_tick(db)          # once per local date (marker row), safe with Celery beat too
                    last_daily = lt.tm_yday
                workflow.maybe_send_digests(db)      # Monday 08:00 project-local, once per ISO week (UJ-15)
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(_: FastAPI):
    from app.config import validate_startup
    validate_startup()                    # section 18: refuse to start in production when a required variable is missing
    init_db()
    from app.persist import seed_geo_points
    with sessionmaker(get_engine(), expire_on_commit=False)() as _db:
        seed_geo_points(_db)
        _db.commit()
    from app.conductor import events
    events.start_listener()
    # with Celery beat running, the in-process scheduler stays off (SCHEDULER=off)
    task = asyncio.create_task(scheduler()) if os.getenv("SCHEDULER", "on") == "on" else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="Procurement Desk API", version="1.0.0", lifespan=lifespan)

FEATURE_ROUTES = [("/api/v1/ask", "features.ask_why"), ("/api/v1/portal", "features.bid_links"), ("/b/", "features.bid_links"),
                  ("/api/v1/intake", "features.email_intake"), ("/api/v1/watch", "features.global_watch"),
                  ("/api/v1/alerts", "features.global_watch")]


_PORTAL_TOKEN = re.compile(r"^/(?:b|api/v1/portal)/([A-Za-z0-9_\-]{16,})(?:/|$)")
PORTAL_RATE_PER_MIN = 30


@app.middleware("http")
async def platform(request: Request, call_next):
    path = request.url.path
    t0 = time.perf_counter()
    m = _PORTAL_TOKEN.match(path)
    if m:                                                    # 12.8: bid links, 30 requests/min per token and IP
        from app import ratelimit
        ok, retry = ratelimit.hit(f"portal:{ratelimit.token_key(m.group(1))}:{truncate_ip(client_ip(request))}", PORTAL_RATE_PER_MIN)
        if not ok:
            return JSONResponse({"type": "rate_limited", "title": "Too many requests on this bid link. Please wait a minute.",
                                 "status": 429}, status_code=429, media_type="application/problem+json",
                                headers={"Retry-After": str(retry)})
    Session = sessionmaker(get_engine(), expire_on_commit=False)
    with Session() as db:
        for prefix, key in FEATURE_ROUTES:                                             # AC-AD-04
            if path.startswith(prefix) and not runtime_config.get(db, key):
                return JSONResponse({"type": "feature_disabled", "title": "This feature is switched off.", "status": 403}, status_code=403)
        if ("/alternatives" in path and not runtime_config.get(db, "features.alternatives")) or \
                (path.endswith("/what-if") and not runtime_config.get(db, "features.what_if")):
            return JSONResponse({"type": "feature_disabled", "title": "This feature is switched off.", "status": 403}, status_code=403)
        if runtime_config.get(db, "maintenance.on") and request.method in ("POST", "PUT", "PATCH", "DELETE") \
                and path.startswith("/api/v1/") and not path.startswith("/api/v1/admin"):
            return JSONResponse({"type": "maintenance", "title": runtime_config.get(db, "maintenance.message"), "status": 503}, status_code=503)
    import uuid as _uuid
    rid = request.headers.get("x-request-id") or _uuid.uuid4().hex[:16]
    resp = await call_next(request)
    resp.headers["X-Request-ID"] = rid
    if path.startswith("/api/") and not path.endswith("/events/stream"):
        reqlog.info("request", extra={"request_id": rid, "method": request.method, "path": redact(path), "status": resp.status_code,
                                      "ms": int((time.perf_counter() - t0) * 1000)})
    if path.startswith("/api/") or path.startswith("/b/") or path.startswith(f"/{routes_admin.PREFIX}/"):
        try:
            ua, ip = parse_ua(request.headers.get("user-agent", "")), client_ip(request)
            with Session() as db:
                if runtime_config.get(db, "features.analytics") and not path.endswith("/events/stream"):
                    actor = "admin" if path.startswith("/api/v1/admin") or path.startswith(f"/{routes_admin.PREFIX}/") else \
                        "vendor" if path.startswith(("/api/v1/portal", "/b/")) else "user"
                    uid = None
                    if request.cookies.get("pd_uid"):
                        try:
                            from app.deps import _signer
                            uid = _signer().loads(request.cookies["pd_uid"]).partition(":")[0]
                        except Exception:
                            uid = None
                    db.add(UsageEvent(user_id=uid, path=redact(path)[:200], method=request.method, status=resp.status_code, actor_type=actor,
                                      ip_trunc=truncate_ip(ip), os=ua["os"], device=ua["device"], browser=ua["browser"],
                                      latency_ms=int((time.perf_counter() - t0) * 1000), **geo(ip)))
                    db.commit()
        except Exception:
            log.exception("usage logging failed")
    return resp


@app.exception_handler(StarletteHTTPException)
async def problem(request: Request, exc: StarletteHTTPException):
    """RFC 9457 problem+json for the API; the plain 404 page elsewhere (same bytes as a wrong admin token)."""
    if not request.url.path.startswith("/api/"):
        if exc.status_code == 404:
            return routes_admin.not_found()
    if request.url.path.startswith("/api/v1/admin") and exc.status_code == 404 and exc.detail == "Not found":
        return routes_admin.not_found()
    detail = exc.detail if isinstance(exc.detail, str) else None
    body = {"type": "about:blank", "title": detail or "Error", "status": exc.status_code, "detail": detail}
    if not isinstance(exc.detail, str):
        body["errors"] = exc.detail
    return JSONResponse(body, status_code=exc.status_code, media_type="application/problem+json")


@app.exception_handler(RequestValidationError)
async def validation(request: Request, exc: RequestValidationError):
    errs = [{"field": ".".join(str(x) for x in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
    return JSONResponse({"type": "validation_error", "title": "Please check the highlighted fields.", "status": 422, "errors": errs},
                        status_code=422, media_type="application/problem+json")


for r in (routes_core, routes_packages, routes_items, routes_agents, routes_corrections):
    app.include_router(r.router)
app.include_router(routes_admin.router)
app.include_router(routes_admin.api)


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok"}


@app.get("/b/{token}", include_in_schema=False)
def vendor_portal(token: str):
    page = WEB_OUT / "portal" / "index.html" if USE_WEB else FRONTEND / "portal.html"
    return FileResponse(page, headers={"Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"})


@app.get("/privacy", include_in_schema=False)
def privacy():
    return HTMLResponse("<!doctype html><title>Privacy</title><h1>Privacy notice</h1><p>Procurement Desk stores your name and email to keep "
                        "your projects separate, and records how the product is used (pages, device, approximate location, truncated "
                        "IP) to improve it. No third-party trackers or advertising cookies are used.</p>")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_OUT / "index.html" if USE_WEB else FRONTEND / "index.html")


if (FRONTEND / "static").exists():
    app.mount("/static", StaticFiles(directory=FRONTEND / "static"), name="static")

class _WebFiles(StaticFiles):
    """Unknown paths answer with the same bytes as a wrong console token (AC-AD-01)."""
    async def get_response(self, path, scope):
        from starlette.exceptions import HTTPException as StarletteHTTPException
        from app.api.routes_admin import not_found
        try:
            r = await super().get_response(path, scope)
        except StarletteHTTPException as e:
            if e.status_code != 404:
                raise
            return not_found()
        return not_found() if r.status_code == 404 else r


if USE_WEB:  # mounted last so API, admin and portal routes win; html=True serves /items/ → items/index.html
    app.mount("/", _WebFiles(directory=WEB_OUT, html=True), name="web")
