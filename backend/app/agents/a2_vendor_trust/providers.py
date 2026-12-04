"""Registry provider plug-ins for A2 (spec 14, "Registry adapter interface").

`make_provider()` honours REGISTRY_MODE:
- mock (default, demo): MockRegistryProvider reading data/mock_registry/*.json (synthetic vendors only).
- live: LiveRegistryProvider composed of the configured public/licensed sources:
    * debarment CSV snapshots in DEBARMENT_LISTS_DIR (columns: name, source, date[, url]) - public lists kept
      with their source and snapshot date;
    * SAM.gov Exclusions API (US federal exclusions; SAM_GOV_API_KEY, free from api.data.gov);
    * RDAP domain registration date (rdap.org bootstrap) for domain_age, only when WHOIS_ENABLED=true.
  GST/MCA verification needs a licensed provider; none is wired, so those checks stay "not checked" (never "pass").
Captcha-protected pages are never scraped. Every live lookup failure degrades to "not checked".
"""
from __future__ import annotations

import csv
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx
from rapidfuzz import fuzz

from app.agents.a2_vendor_trust.agent import MockRegistryProvider, RegistryProvider
from app.config import REPO_ROOT

log = logging.getLogger("a2.providers")
SAM_URL = "https://api.sam.gov/entity-information/v4/exclusions"
RDAP_URL = "https://rdap.org/domain/{domain}"
FREE_MAIL = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "rediffmail.com", "yahoo.co.in", "proton.me", "protonmail.com"}


def load_debarment_csvs(directory: str | Path) -> dict:
    """Merge every *.csv snapshot. Returns {"names": [...], "source": "...", "url": None, "entries": [...]}"""
    d = Path(directory)
    d = d if d.is_absolute() else REPO_ROOT / d
    entries: list[dict] = []
    if d.exists():
        for p in sorted(d.glob("*.csv")):
            with open(p, encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    if not row.get("name"):
                        continue
                    if not row.get("source") or not row.get("date"):
                        log.warning("debarment snapshot %s row without source/date ignored", p.name)
                        continue
                    entries.append({"name": row["name"].strip(), "source": row["source"].strip(), "date": row["date"].strip(),
                                    "url": (row.get("url") or "").strip() or None, "file": p.name})
    sources = sorted({f"{e['source']} (snapshot {e['date']})" for e in entries})
    return {"names": [e["name"] for e in entries], "source": "; ".join(sources) or "no debarment snapshots configured",
            "url": None, "entries": entries}


def sam_exclusions(legal_name: str, api_key: str, client: httpx.Client | None = None) -> list[dict]:
    """Exact-ish name search in SAM.gov exclusions. Returns matching records (empty list = not excluded)."""
    c = client or httpx.Client(timeout=20)
    r = c.get(SAM_URL, params={"api_key": api_key, "exclusionName": legal_name, "page": 0, "size": 10})
    r.raise_for_status()
    data = r.json()
    rows = data.get("excludedEntity") or data.get("exclusionDetails") or []
    out = []
    for e in rows:
        name = (e.get("exclusionIdentification") or {}).get("entityName") or e.get("name") or ""
        if name and fuzz.token_set_ratio(name.lower(), legal_name.lower()) >= 95:
            out.append({"name": name, "type": (e.get("exclusionDetails") or {}).get("exclusionType")})
    return out


def rdap_domain_age_days(domain: str, client: httpx.Client | None = None, today: datetime | None = None) -> int | None:
    c = client or httpx.Client(timeout=20, follow_redirects=True)
    r = c.get(RDAP_URL.format(domain=domain))
    if r.status_code == 404:
        return None
    r.raise_for_status()
    for ev in r.json().get("events", []):
        if ev.get("eventAction") == "registration" and ev.get("eventDate"):
            reg = datetime.fromisoformat(ev["eventDate"].replace("Z", "+00:00"))
            return ((today or datetime.now(timezone.utc)) - reg).days
    return None


def _domain_of(identity: dict) -> str | None:
    if identity.get("website"):
        host = urlparse(identity["website"] if "//" in identity["website"] else "//" + identity["website"]).hostname
        if host:
            return host.removeprefix("www.")
    if identity.get("email") and "@" in identity["email"]:
        dom = identity["email"].split("@")[-1].lower()
        return None if dom in FREE_MAIL else dom
    return None


class LiveRegistryProvider(RegistryProvider):
    name = "live"

    def __init__(self, debarment_dir: str | None = None, sam_api_key: str | None = None, whois_enabled: bool | None = None,
                 client: httpx.Client | None = None):
        self.debarment_dir = debarment_dir or os.getenv("DEBARMENT_LISTS_DIR", "data/debarment")
        self.sam_api_key = sam_api_key if sam_api_key is not None else os.getenv("SAM_GOV_API_KEY", "")
        self.whois_enabled = whois_enabled if whois_enabled is not None else os.getenv("WHOIS_ENABLED", "false").lower() == "true"
        self.client = client
        self._extra_debarred: list[str] = []
        self._extra_sources: list[str] = []

    def lookup(self, identity: dict) -> dict | None:
        rec: dict = {}
        name = identity.get("legal_name")
        if name and self.sam_api_key:
            try:
                hits = sam_exclusions(name, self.sam_api_key, self.client)
                self._extra_sources.append("SAM.gov Exclusions API")
                self._extra_debarred += [h["name"] for h in hits]
            except Exception as e:                       # provider failure = not checked, never pass
                log.warning("SAM.gov lookup failed: %s", e)
        dom = _domain_of(identity)
        if dom and self.whois_enabled:
            try:
                age = rdap_domain_age_days(dom, self.client)
                if age is not None:
                    rec["domain"] = {"name": dom, "age_days": age, "source": "RDAP registration date (rdap.org)",
                                     "url": RDAP_URL.format(domain=dom)}
            except Exception as e:
                log.warning("RDAP lookup failed for %s: %s", dom, e)
        return rec or None

    def debarment(self) -> dict:
        d = load_debarment_csvs(self.debarment_dir)
        src = "; ".join([d["source"]] + sorted(set(self._extra_sources)))
        return {"names": d["names"] + self._extra_debarred, "source": src, "url": None}


def make_provider() -> RegistryProvider:
    mode = os.getenv("REGISTRY_MODE", "mock").lower()
    if mode == "live":
        return LiveRegistryProvider()
    return MockRegistryProvider()
