"""First-party usage analytics (spec 22.5): device parse, truncated IP, local GeoIP lookup."""
from __future__ import annotations

import ipaddress
import os
import re
from functools import lru_cache

from fastapi import Request
from user_agents import parse

from app.config import REPO_ROOT

ADMIN_PREFIX = os.getenv("ADMIN_PATH_PREFIX", "console")
_REDACT = re.compile(rf"^/{re.escape(ADMIN_PREFIX)}/[^/?#]+")


def redact(path: str) -> str:
    """AC-AD-02: the admin token never reaches logs or analytics."""
    return _REDACT.sub(f"/{ADMIN_PREFIX}/***", path)


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    return (fwd.split(",")[0].strip() if fwd and os.getenv("TRUST_PROXY_HEADERS", "false") == "true" else
            (request.client.host if request.client else "0.0.0.0"))


def truncate_ip(ip: str) -> str:
    if os.getenv("ANALYTICS_STORE_FULL_IP", "false") == "true":
        return ip
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return "unknown"
    net = ipaddress.ip_network(f"{ip}/{24 if a.version == 4 else 48}", strict=False)
    return str(net.network_address)


def parse_ua(ua: str) -> dict:
    u = parse(ua or "")
    os_name = u.os.family
    if "CrOS" in (ua or ""):
        os_name = "ChromeOS"
    elif os_name == "Mac OS X":
        os_name = "macOS"
    device = "mobile" if u.is_mobile else "tablet" if u.is_tablet else "bot" if u.is_bot else "desktop"
    browser = u.browser.family.replace("Mobile Safari", "Safari").replace("Chrome Mobile", "Chrome").replace(" Mobile", "")
    return {"os": os_name, "os_version": u.os.version_string, "device": device, "browser": browser,
            "browser_version": u.browser.version_string, "brand": u.device.brand, "model": u.device.model}


@lru_cache
def _geo_reader():
    path = REPO_ROOT / os.getenv("GEOIP_DB_PATH", "data/geoip/GeoLite2-City.mmdb")
    if not path.exists():
        return None
    import geoip2.database
    return geoip2.database.Reader(str(path))


def geo(ip: str) -> dict:
    r = _geo_reader()
    if r is None:
        return {"country": None, "city": None}
    try:
        g = r.city(ip)
        return {"country": g.country.name, "city": g.city.name}
    except Exception:
        return {"country": None, "city": None}


def geo_full(ip: str) -> dict:
    """Country, region, city, coordinates and time zone from the local database (no external call)."""
    r = _geo_reader()
    out = {"country": None, "region": None, "city": None, "lat": None, "lon": None, "tz": None}
    if r is None:
        return out
    try:
        g = r.city(ip)
        sub = g.subdivisions.most_specific.name if g.subdivisions else None
        return {"country": g.country.name, "region": sub, "city": g.city.name, "lat": g.location.latitude,
                "lon": g.location.longitude, "tz": g.location.time_zone}
    except Exception:
        return out


def analytics_allowed(request: Request) -> bool:
    """ANALYTICS_ENABLED master switch and Do Not Track (ANALYTICS_RESPECT_DNT)."""
    if os.getenv("ANALYTICS_ENABLED", "true").lower() == "false":
        return False
    if os.getenv("ANALYTICS_RESPECT_DNT", "true").lower() == "true" and (request.headers.get("dnt") == "1"
                                                                        or request.headers.get("sec-gpc") == "1"):
        return False
    return True


def session_id_for(request: Request, explicit: str | None) -> str:
    """Browser-provided session id, else a daily pseudonymous id from truncated IP + user agent."""
    import hashlib
    from datetime import date
    if explicit and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", explicit):
        return explicit
    base = f"{truncate_ip(client_ip(request))}|{request.headers.get('user-agent', '')}|{date.today().isoformat()}"
    return hashlib.sha256(base.encode()).hexdigest()[:32]


def upsert_session(db, request: Request, events: list[dict], user_id: str | None, actor_type: str = "user",
                   meta: dict | None = None) -> str:
    """22.5 pipeline: one analytics_sessions row per browser session (duration, pages, entry/exit, geo, device, display)."""
    from datetime import datetime, timezone
    from app.models import AnalyticsSession
    meta = meta or {}
    sid = session_id_for(request, meta.get("session_id") or next((e.get("session_id") for e in events if e.get("session_id")), None))
    at = datetime.now(timezone.utc)
    row = db.get(AnalyticsSession, sid)
    ip = client_ip(request)
    if row is None:
        ua = parse_ua(request.headers.get("user-agent", ""))
        g = geo_full(ip)
        row = AnalyticsSession(id=sid, user_id=user_id, actor_type=actor_type, started_at=at, last_seen_at=at, ip_trunc=truncate_ip(ip),
                               os=ua["os"], os_version=(ua["os_version"] or None), device_type=ua["device"],
                               device_brand=ua.get("brand"), device_model=ua.get("model"), browser=ua["browser"],
                               browser_version=(ua["browser_version"] or None), country=g["country"], region=g["region"],
                               city=g["city"], lat=g["lat"], lon=g["lon"], tz=meta.get("tz") or g["tz"], pages=0, events=0,
                               entry_path=None, duration_s=0)
        db.add(row)
    started = row.started_at if row.started_at.tzinfo else row.started_at.replace(tzinfo=timezone.utc)
    row.last_seen_at = at
    row.duration_s = int((at - started).total_seconds())
    row.user_id = row.user_id or user_id
    row.events = (row.events or 0) + len(events)
    for e in events:
        path = str(e.get("path", ""))[:200] or None
        if e.get("name", "page_view") == "page_view":
            row.pages = (row.pages or 0) + 1
            row.entry_path = row.entry_path or path
            row.exit_path = path or row.exit_path
    for k in ("screen", "language", "theme"):
        v = meta.get(k) or next((e.get(k) for e in events if e.get(k)), None)
        if v:
            setattr(row, k, str(v)[:20])
    return sid
