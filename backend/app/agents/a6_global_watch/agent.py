"""A6 Global Watch (spec section 9, A6).

relevance (gazetteer) -> rubric classification (LLM seam; deterministic rubric
here) -> corroboration by distinct registrable domains -> single-source cap 7
(AC-11.1 / AC-A6.2) -> resolution -> item mapping -> alert routing (BR-40)."""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from app.agents.base import BaseAgent, Envelope, RunMeta, SourceBook, band
from app.config import load_yaml

_WATCH = load_yaml("watch.yaml")                     # config/watch.yaml is the single source (spec 18)
ALERT_MIN_INDEPENDENT_SOURCES = int(_WATCH["corroboration"]["min_independent_sources"])
SINGLE_SOURCE_CAP = int(_WATCH["corroboration"]["single_source_cap"])

# Rubric (matches the dataset card): category -> (severity, delay_low, delay_high)
RUBRIC = {cat: (int(r["severity"]), int(r["delay_low"]), int(r["delay_high"])) for cat, r in _WATCH["rubric"].items()}

_R = lambda p: re.compile(p, re.I)  # noqa: E731
_ATTACK = _R(r"\b(attack\w*|armed boarding|gunmen|rocket|missile|drone|strikes? on|struck by|fire[sd]? on|shot at|pirates?|seize[sd]?|hijack\w*|gunboats?|vessel strikes?)\b")
_LABOUR = _R(r"\b(walkout|stoppage|industrial action|labour action|labor action|warning strike|dockers|union|dock workers|lashers|truckers|hauliers|crane (crews|operators)|strike (from|notice|next|planned)|call strike|give notice|vote for)\b")
_PARTIAL = _R(r"\b(some|few|fewer|reduced|restricted|slow(s|ed|er)?|trim\w*|partial\w*|daylight|cut(ting)? frequency|additional checks|extra checks|delays? of a day)\b")
_CLOSE = _R(r"\b(closed|closes|closure|shut\w*|sealed|blocked|frozen|halt\w*|suspend\w*|stops? all|stopped|barred|may pass|no (tankers|vessels?|ships)|not allowed|blockade|on hold)\b")
_CYCLONE = _R(r"\b(cyclone|typhoon|hurricane)\b")
_LANDFALL = _R(r"\b(landfall|crosses coast|came ashore|slams|strikes|hit the|hits|makes landfall|made landfall)\b")
_FIRE = _R(r"\b(fire|blaze|gutted|explosion)\b")
_PLANT = _R(r"\b(factory|plant|works|mill|maker|manufacturer|assembly line)\b")
_WARN = _R(r"\b(warning|alert|advisory|forecast)\b")
_CONGEST = _R(r"\b(congestion|congested|queue\w*|occupancy|backlog|waiting time|wait longer|crowded|yard utilisation|berthing delays)\b")
_CUSTOMS = _R(r"\b(customs|tariff code|hs (code|classification)|import documentation|documentation rule|importers?|clearance)\b")
_MINOR = _R(r"\b(brief\w*|few (extra )?hours|short|minor|glitch|outage|fixed|restored|resolved by|small knock-on|handful)\b")
_RESOLVED = _R(r"(?<!no )(?<!without )\b(reopened|reopens|has reopened|resumed|resumes|lifted|traffic restored|back to normal|all clear)\b")


def points() -> list[dict]:
    return load_yaml("geo_points.yaml")["points"]


def match_location(text: str) -> dict | None:
    best = None
    for p in points():
        for a in sorted(p["aliases"], key=len, reverse=True):
            if re.search(rf"\b{re.escape(a)}\b", text, re.I):
                if best is None or (p["kind"] == "chokepoint" and best["kind"] != "chokepoint"):
                    best = p
                break
    return best


def classify(text: str, kind: str | None) -> tuple[str, str]:
    """Deterministic rubric classifier (LLM_FAST seam). Returns (category, status)."""
    status = "resolved" if _RESOLVED.search(text) else "reported"
    if _ATTACK.search(text) and not _LABOUR.search(text):
        return "armed_attack_shipping", status
    if _LABOUR.search(text):
        return "strike_announced", "speculative" if re.search(r"\b(plan\w*|vote|notice|next week|from (monday|tuesday|friday))\b", text, re.I) else status
    if _FIRE.search(text) and _PLANT.search(text):
        return "factory_fire", status
    if _CYCLONE.search(text) and _LANDFALL.search(text):
        return "cyclone_landfall", status
    if _WARN.search(text) and re.search(r"\b(wind|gust|rain|storm|fog|visibility|weather)\b", text, re.I) and not _CLOSE.search(text):
        return "weather_warning", "speculative"
    if _CUSTOMS.search(text):
        return "customs_change", status
    if _PARTIAL.search(text) and not re.search(r"\b(indefinite\w*|until further notice|no reopening|all (commercial )?(transits|traffic|vessels?|shipping))\b", text, re.I):
        return "partial_disruption" if kind == "chokepoint" else ("minor_delay" if _MINOR.search(text) else "congestion"), status
    if _CLOSE.search(text) and not _MINOR.search(text):
        return ("chokepoint_closure" if kind == "chokepoint" else "port_closure"), status
    if _MINOR.search(text) and re.search(r"\b(delay\w*|outage|glitch|breakdown|maintenance|slowdown|pauses?|fixed|resolved|restored)\b", text, re.I):
        return "minor_delay", status
    if _CONGEST.search(text):
        return "congestion", status
    return "irrelevant", status


def llm_classify(text: str, fallback_loc: dict, run_id: str | None = None):
    """Rubric classification with `a6.classify_event` (LLM_FAST). Used only if the evidence quote is in the article
    and the location is a known place; severity and delay always come from the rubric. Returns
    (category, status, location, llm_result) or None (use the deterministic classifier)."""
    from app.llm import router
    from app.llm.router import Source
    from app.trust.grounding import verified_in
    if not router.prompt_available("a6.classify_event"):
        return None
    pts = points()
    res = router.try_complete("a6.classify_event", {"rubric": _WATCH.get("rubric_prompt", ""), "categories": list(RUBRIC),
                                                    "places": [{"code": p["code"], "name": p["name"]} for p in pts]},
                              sources=[Source("N1", text, file="news")], run_id=run_id)
    if res is None:
        return None
    ec = res.data
    if not ec.evidence_quote or not verified_in(ec.evidence_quote, text) or ec.category not in RUBRIC:
        return ("_unverified", None, None, res)
    cat = ec.category if ec.is_relevant else "irrelevant"
    loc = next((p for p in pts if p["code"] == ec.location_code), None) or fallback_loc
    return cat, ec.status, loc, res


def registrable_domain(url: str, source: str | None = None) -> str:
    host = (urlparse(url).hostname or source or "").lower()
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "gov", "ac", "net") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


@dataclass
class WatchEvent:
    group_id: str
    location_code: str
    location: str
    category: str
    severity_raw: int
    severity_final: int
    status: str
    delay_low: int
    delay_high: int
    first_seen: str
    sources: list[dict] = field(default_factory=list)
    affected_items: list[str] = field(default_factory=list)
    alert_channels: list[str] = field(default_factory=list)

    @property
    def sources_count(self) -> int:
        return len({s["domain"] for s in self.sources})


def route_channels(sev: int) -> list[str]:
    """BR-40: >= 6 dashboard; >= 8 email + SMS/WhatsApp; 10 adds a voice call."""
    ch = []
    if sev >= 6:
        ch.append("dashboard")
    if sev >= 8:
        ch += ["email", "sms"]
    if sev >= 10:
        ch.append("voice")
    return ch


class GlobalWatchAgent(BaseAgent):
    code, name, version = "A6", "global_watch", "1.0.0"

    def process(self, articles: list[dict], items: list[dict], window_hours: int = 24, run_id: str | None = None) -> list[WatchEvent]:
        """articles: {url,title,description,published_at,source}; items: {code, route:[place names], plant_city}."""
        self._llm_results, self._llm_checked, self._llm_used = [], 0, 0
        groups: dict[tuple, WatchEvent] = {}
        seen_urls: set[str] = set()
        seen_titles: list[str] = []
        for a in sorted(articles, key=lambda x: x.get("published_at", "")):
            h = hashlib.sha256(a["url"].encode()).hexdigest()
            if h in seen_urls:
                continue
            seen_urls.add(h)
            text = f"{a['title']}. {a.get('description', '')}"
            loc = match_location(text)
            if loc is None:
                continue
            got = llm_classify(text, loc, run_id)
            if got is not None:
                self._llm_results.append(got[3])
                self._llm_checked += 1
            if got is not None and got[0] != "_unverified":
                cat, status, loc = got[0], got[1], got[2]
                self._llm_used += 1
            else:                                    # no model, or its quote was not in the article: rubric rules
                cat, status = classify(text, loc["kind"])
            if cat == "irrelevant":
                continue
            sev, lo, hi = RUBRIC[cat]
            if a.get("forecast_severity"):
                sev = a["forecast_severity"]
            key = (loc["code"], cat)
            ts = a.get("published_at") or datetime.now(timezone.utc).isoformat()
            ev = groups.get(key)
            if ev and status == "resolved":
                ev.status = "resolved"
            if ev is None:
                ev = WatchEvent(f"{loc['code']}-{cat}-{ts[:10]}", loc["code"], loc["name"], cat, sev, sev, status, lo, hi, ts)
                groups[key] = ev
            ev.sources.append({"url": a["url"], "title": a["title"], "source": a.get("source"), "published_at": ts,
                               "domain": registrable_domain(a["url"], a.get("source")), "quote": a["title"]})
        out = []
        for ev in groups.values():
            ev.severity_final = ev.severity_raw if ev.sources_count >= ALERT_MIN_INDEPENDENT_SOURCES else min(ev.severity_raw, SINGLE_SOURCE_CAP)
            if ev.status != "resolved" and ev.sources_count >= ALERT_MIN_INDEPENDENT_SOURCES:
                ev.status = "confirmed"
            ev.affected_items = [it["code"] for it in items
                                 if ev.location in it.get("route", []) or (ev.category == "factory_fire" and it.get("plant_city") == ev.location)]
            ev.alert_channels = [] if ev.status == "resolved" else route_channels(ev.severity_final)
            out.append(ev)
        return sorted(out, key=lambda e: -e.severity_final)

    def run(self, articles: list[dict], items: list[dict]) -> Envelope:
        t0 = time.perf_counter()
        book = SourceBook()
        run_id = self.new_run_id()
        events = self.process(articles, items, run_id=run_id)
        out = []
        for e in events:
            sids = [book.add({"type": "web", "url": s["url"], "description": s["title"], "published_at": s["published_at"],
                              "publisher": s["source"]}) for s in e.sources]
            msg = (f"Severity {e.severity_final}: {e.sources[0]['title']} ({e.sources_count} source{'s' if e.sources_count != 1 else ''}). "
                   + (f"Affects {', '.join(e.affected_items)}. " if e.affected_items else "")
                   + f"Expected extra {e.delay_low}-{e.delay_high} days.")
            out.append({"group_id": e.group_id, "location": e.location, "location_code": e.location_code, "category": e.category,
                        "severity_raw": e.severity_raw, "severity_final": e.severity_final, "capped_single_source": e.severity_final < e.severity_raw,
                        "status": e.status, "expected_delay_days_low": e.delay_low, "expected_delay_days_high": e.delay_high,
                        "sources_count": e.sources_count, "source_ids": sids, "affected_items": e.affected_items,
                        "alert_channels": e.alert_channels, "message": msg, "first_seen": e.first_seen})
        top = out[0] if out else None
        summary = (f"{len(out)} event(s); highest severity {top['severity_final']} at {top['location']}." if top else "No relevant events.")
        meta, conf = RunMeta(latency_ms=int((time.perf_counter() - t0) * 1000)), 0.75
        if self._llm_results:
            from app.llm.router import merge_meta
            from app.trust.confidence import raw_confidence
            meta = RunMeta(**{**merge_meta(self._llm_results, meta.model_dump()), "latency_ms": meta.latency_ms})
            conf = min(conf, round(raw_confidence(citations=self._llm_used / max(1, self._llm_checked), method="llm"), 2))
        return Envelope(agent=self.agent_id, agent_version=self.version, run_id=run_id,
                        subject={"type": "watch", "id": "routes", "code": "routes"}, status="ok", summary=summary,
                        result={"events": out}, confidence=conf, confidence_band=band(conf), sources=book.items,
                        run_meta=meta)
