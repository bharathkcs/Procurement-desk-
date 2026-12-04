"""Conductor (spec 8.3, 8.4): the event map and the agent handlers.

Each handler loads its inputs from the database, runs the agent, records an `agent_runs` row (with
idempotency key, models, tokens, cost and a node step log), writes the normalised output tables
(app/persist.py) and a passport stamp, and publishes an SSE event. Agent switches
(enabled/paused/manual/disabled) are checked before every automatic run and a skip is logged.

Orchestration: the public entry points (`on_bid_deadline_passed`, `on_submittal_received`,
`on_lead_time_needed`, `on_risk_needed`) start LangGraph graphs (app/conductor/graphs.py): a package graph
that pauses at `await_award` with `interrupt()` until `POST /decisions` resumes it, and an item graph
submittal -> lead time -> risk -> alternatives. Graphs are checkpointed (SQLite/Postgres), so a restart
resumes from the last completed node. Inside a graph the next step is a graph edge; the matching 8.4 event
is still written to the outbox (status done, `handled_by: graph ...`) as the audit trail. Outside a graph
(LangGraph unavailable, or a handler called directly) the transactional outbox drives the same chain."""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import runtime_config
from app.agents.a2_vendor_trust.agent import VendorTrustAgent
from app.agents.a3_bid_leveling.agent import BidLevelingAgent
from app.agents.a4_submittal.agent import SubmittalAgent
from app.agents.a5_lead_time.agent import LeadTimeAgent
from app.agents.a6_global_watch.agent import GlobalWatchAgent, points
from app.agents.a6_global_watch.providers import DemoFeedProvider
from app.agents.a7_delivery_risk.agent import DeliveryRiskAgent, RiskInputs
from app.agents.a8_alternatives.agent import AlternativesAgent
from app.agents.base import Envelope
from app.conductor import events
from app.config import load_yaml
from app.models import (AgentRun, Alert, Bid, Decision, Document, Item, OutboxEvent, Package, PassportEvent, Project, SettingRow, User,
                        Vendor, VendorCheck, WatchEventRow, now)
from app.notify import service as notify
from app.conductor.outbox import emit

log = logging.getLogger("conductor")

# Execution context (set by the outbox dispatcher and by graph nodes)
CURRENT_EVENT: contextvars.ContextVar[str | None] = contextvars.ContextVar("pdesk_event", default=None)
IN_GRAPH: contextvars.ContextVar[str | None] = contextvars.ContextVar("pdesk_graph", default=None)       # thread id
CURRENT_NODE: contextvars.ContextVar[dict | None] = contextvars.ContextVar("pdesk_node", default=None)
NODE_RUNS: contextvars.ContextVar[list | None] = contextvars.ContextVar("pdesk_node_runs", default=None)


class _StepLog(list):
    """Recent conductor steps for the Activity log. Appends stay in memory as a cache; slicing reads the
    durable sources (agent_runs.steps + outbox_events), so the log survives restarts and is shared by
    every process. Falls back to the in-memory cache if the database cannot be read."""

    def __getitem__(self, idx):
        if isinstance(idx, slice):
            try:
                from sqlalchemy.orm import sessionmaker

                from app.db import get_engine
                with sessionmaker(get_engine())() as db:
                    return recent_steps(db, limit=500)[idx]
            except Exception:
                pass
        return list.__getitem__(self, idx)


STEP_LOG: _StepLog = _StepLog()


def _step(event: str, action: str, outcome: str, **kw) -> None:
    STEP_LOG.append({"at": now().isoformat(timespec="seconds"), "event": event, "action": action, "outcome": outcome, **kw})
    del STEP_LOG[:-500]


def durable_step(db: Session, project: Project | None, node: str, outcome: str, start: datetime | None = None, **kw) -> None:
    """A conductor step that produced no agent run (unseal, await_award, a skipped agent...): kept as a done
    outbox row (CONDUCTOR_STEP) so the Activity log is durable."""
    if project is None:
        return
    db.add(OutboxEvent(event="CONDUCTOR_STEP", project_id=project.id, status="done", processed_at=now(),
                       payload={"node": node, "outcome": outcome, "start": (start or now()).isoformat(timespec="milliseconds"),
                                "end": now().isoformat(timespec="milliseconds"), "thread": IN_GRAPH.get(), **kw}))
    db.flush()


def allowed(db: Session, code: str, automatic: bool = True, project: Project | None = None) -> bool:
    mode = runtime_config.agent_mode(db, code)
    if mode in ("paused", "disabled") or (automatic and mode == "manual"):
        _step("-", f"run {code}", f"skipped_{mode}")
        durable_step(db, project, f"run {code}", f"skipped_{mode}")
        return False
    return True


def chain(db: Session, event: str, project: Project, **payload) -> None:
    """Emit the next 8.4 event. Inside a graph the graph's edge does the work, so the event is written as an
    already-handled audit row instead of being dispatched a second time."""
    if IN_GRAPH.get():
        db.add(OutboxEvent(event=event, project_id=project.id, status="done", processed_at=now(),
                           payload={**payload, "handled_by": f"graph {IN_GRAPH.get()}"}))
        db.flush()
        return
    emit(db, event, project, **payload)


def recent_steps(db: Session, project_id: str | None = None, limit: int = 50) -> list[dict]:
    """Activity log: node steps of agent runs and the outbox events, oldest first."""
    q = select(AgentRun).where(AgentRun.steps.is_not(None))
    o = select(OutboxEvent)
    if project_id:
        q, o = q.where(AgentRun.project_id == project_id), o.where(OutboxEvent.project_id == project_id)
    out: list[dict] = []
    for r in db.scalars(q.order_by(AgentRun.started_at.desc()).limit(limit)):
        for st in r.steps or []:
            out.append({"at": st.get("start"), "event": st.get("node"), "action": f"{r.agent} {r.subject_key or ''}".strip(),
                        "outcome": st.get("outcome"), "run_id": r.id, "end": st.get("end"), "thread": st.get("thread")})
    for e in db.scalars(o.order_by(OutboxEvent.created_at.desc()).limit(limit)):
        pl = e.payload or {}
        if e.event == "CONDUCTOR_STEP":
            out.append({"at": pl.get("start"), "event": pl.get("node"), "action": pl.get("thread") or "conductor",
                        "outcome": pl.get("outcome"), "end": pl.get("end")})
        else:
            at = e.created_at.isoformat(timespec="milliseconds") if e.created_at else None
            out.append({"at": at, "event": e.event, "action": pl.get("handled_by") or "dispatch", "outcome": e.status,
                        "event_id": e.id, "attempts": e.attempts})
    out.sort(key=lambda x: str(x.get("at") or ""))
    return out[-limit:]


def latest_run(db: Session, project_id: str, agent_prefix: str, subject_key: str) -> AgentRun | None:
    return db.scalar(select(AgentRun).where(AgentRun.project_id == project_id, AgentRun.subject_key == subject_key,
                                            AgentRun.agent.like(f"{agent_prefix}%")).order_by(AgentRun.started_at.desc()).limit(1))


def idempotency_key(agent: str, subject_key: str) -> str | None:
    """Event id + agent (+ subject, since one event can run an agent for several bidders)."""
    ev = CURRENT_EVENT.get()
    if not ev:
        return None
    return f"{ev}:{agent[:2]}:{hashlib.sha256(subject_key.encode()).hexdigest()[:16]}"


def record(db: Session, project: Project, env: Envelope, subject_key: str, event_type: str, trigger: str = "event",
           item: Item | None = None, package: Package | None = None, input_hash: str | None = None) -> AgentRun:
    key = idempotency_key(env.agent, subject_key)
    if key:
        dup = db.scalar(select(AgentRun).where(AgentRun.idempotency_key == key))
        if dup is not None:                               # a re-delivered event never creates a second run (NFR-03)
            _step(event_type, f"{env.agent} {subject_key}", "duplicate_skipped")
            return dup
    meta = env.run_meta
    node = CURRENT_NODE.get()
    started = now() - timedelta(milliseconds=meta.latency_ms or 0)
    step = {"node": node["node"] if node else f"run {env.agent[:2]}", "thread": node.get("thread") if node else None,
            "start": (node["start"] if node else started).isoformat(timespec="milliseconds"),
            "end": now().isoformat(timespec="milliseconds"), "outcome": env.status}
    run = AgentRun(id=env.run_id, project_id=project.id, subject_key=subject_key, agent=env.agent, trigger=trigger,
                   trigger_ref=CURRENT_EVENT.get() or IN_GRAPH.get(), status=env.status, input_hash=input_hash, idempotency_key=key,
                   envelope=json.loads(env.model_dump_json()), models=list(meta.models or []) or ["rules"], tokens_in=meta.tokens_in,
                   tokens_out=meta.tokens_out, cost_usd=meta.cost_usd, latency_ms=meta.latency_ms, steps=[step],
                   error=(env.handoff_reason or env.summary) if env.status == "failed" else None, started_at=started, ended_at=now())
    db.add(run)
    db.flush()
    runs = NODE_RUNS.get()
    if runs is not None:
        runs.append(run)
    from app.persist import persist_envelope
    persist_envelope(db, project, env, run, item=item, package=package)
    db.add(PassportEvent(project_id=project.id, item_id=item.id if item else None, package_id=package.id if package else None,
                         agent=env.agent[:2], event_type=event_type, summary=env.summary, confidence=env.confidence,
                         status=env.status, run_id=run.id))
    db.flush()
    events.publish("run.finished", {"project_id": project.id, "agent": env.agent, "status": env.status, "run_id": env.run_id,
                                    "subject": subject_key, "summary": env.summary, "at": now().isoformat(timespec="seconds")})
    return run


def _parsed(doc: Document):
    from app.services import load_parsed
    return load_parsed(doc)


# --------------------------------------------------------------------------- package flow
def open_bids(db: Session, pkg: Package) -> list[Bid]:
    """Latest open version per vendor."""
    bids = list(db.scalars(select(Bid).where(Bid.package_id == pkg.id, Bid.status == "open").order_by(Bid.version)))
    latest: dict[str, Bid] = {}
    for b in bids:
        latest[b.vendor_name] = b
    return list(latest.values())


def on_bid_deadline_passed(db: Session, project: Project, pkg: Package, actor: str = "beat") -> None:
    """BID_DEADLINE_PASSED: unseal; A2 for all bidders, then A3; pause for the award decision (package graph)."""
    if not IN_GRAPH.get():
        from app.conductor import graphs
        if graphs.run_package(db, project, pkg, actor) is not None:
            return
    unseal(db, project, pkg, actor)
    bids = open_bids(db, pkg)
    labels = run_a2_for_package(db, project, pkg, bids)
    run_a3(db, project, pkg, labels)


def unseal(db: Session, project: Project, pkg: Package, actor: str = "beat") -> None:
    for b in db.scalars(select(Bid).where(Bid.package_id == pkg.id, Bid.status == "sealed")):
        b.status = "open"
    pkg.unsealed_at = pkg.unsealed_at or now()
    pkg.status = "closed"
    db.flush()
    _step("BID_DEADLINE_PASSED", f"unseal {pkg.code}", "done", by=actor)


def _bid_docs(db: Session, bid: Bid) -> list[Document]:
    return [d for d in (db.get(Document, i) for i in (bid.document_ids or [])) if d is not None and d.mime == "application/pdf"]


def run_a2_for_package(db: Session, project: Project, pkg: Package, bids: list[Bid], trigger: str = "event") -> dict[str, str]:
    labels: dict[str, str] = {}
    if not allowed(db, "A2", trigger != "user", project):
        return labels                                   # A3 continues; vendors shown as "not checked"
    parsed = {b.vendor_name: [_parsed(d) for d in _bid_docs(db, b)] for b in bids}
    totals = {}
    for b in bids:                                      # quoted totals for the price-sanity check
        if b.form and b.form.get("total_price"):
            totals[b.vendor_name] = float(b.form["total_price"])
    if len(totals) < len(bids):
        pre = BidLevelingAgent().run([d for ds in parsed.values() for d in ds[:1]], package_code=pkg.code)
        for v in pre.result["vendors"]:
            totals.setdefault(v["vendor"], v["quoted_total"])
    for b in bids:
        env = VendorTrustAgent().run(b.vendor_name, parsed[b.vendor_name], form=(b.form or {}).get("identity"),
                                     quoted_total=totals.get(b.vendor_name), peer_totals=list(totals.values()))
        v = save_vendor(db, project, env)
        record(db, project, env, f"vendor:{b.vendor_name}", "vendor_assessed", trigger, package=pkg)
        _save_contacts(db, v, b)
        labels[b.vendor_name] = env.result["label"]
    _step("VENDOR_ASSESSED", f"A2 x{len(bids)} for {pkg.code}", "done")
    return labels


def _save_contacts(db: Session, vendor: Vendor, bid: Bid) -> None:
    """vendor_contacts from the bid form (contact person, phone) and the invite e-mail (UJ-03, UJ-04)."""
    from app.models import Invite
    from app.persist import add_vendor_contact
    inv = db.get(Invite, bid.invite_id) if bid.invite_id else None
    form = bid.form or {}
    add_vendor_contact(db, vendor, form.get("contact_person"), inv.email if inv else form.get("email"), form.get("phone"))
    if inv is not None and not vendor.email:
        vendor.email = inv.email
    db.flush()


def save_vendor(db: Session, project: Project, env: Envelope) -> Vendor:
    r = env.result
    v = db.scalar(select(Vendor).where(Vendor.project_id == project.id, Vendor.name == r["vendor"]))
    if v is None:
        v = Vendor(project_id=project.id, name=r["vendor"])
        db.add(v)
        db.flush()
    v.label, v.ml_risk_score, v.assessed_at, v.last_run_id = r["label"], r["ml_risk_score"], now(), env.run_id
    v.gstin = r["identity"].get("gstin") or v.gstin
    for old in db.scalars(select(VendorCheck).where(VendorCheck.vendor_id == v.id)):
        db.delete(old)
    for c in r["checks"]:
        db.add(VendorCheck(vendor_id=v.id, check_type=c["type"], result=c["result"], value=c["value"], evidence_text=c["evidence"],
                           source_name=c["source_name"], source_url=c["source_url"], checked_at=c["checked_at"], provider=c["provider"]))
    db.flush()
    return v


def run_a3(db: Session, project: Project, pkg: Package, labels: dict[str, str] | None = None, trigger: str = "event") -> AgentRun | None:
    if not allowed(db, "A3", trigger != "user", project):
        return None
    bids = open_bids(db, pkg)
    if len(bids) < 2:
        _step("LEVELING", pkg.code, "insufficient_bids")
        return None
    if labels is None:
        labels = {v.name: v.label for v in db.scalars(select(Vendor).where(Vendor.project_id == project.id)) if v.label}
    docs = [d for b in sorted(bids, key=lambda b: b.vendor_name) for d in _bid_docs(db, b)]
    spec = db.scalar(select(Document).where(Document.package_id == pkg.id, Document.kind == "spec"))
    env = BidLevelingAgent().run([_parsed(d) for d in docs], spec=_parsed(spec) if spec else None, package_code=pkg.code,
                                 trust_labels=labels, category=pkg.category, currency=project.currency)
    run = record(db, project, env, f"package:{pkg.code}", "bids_leveled", trigger, package=pkg,
                 input_hash=hashlib.sha256("".join(sorted(d.sha256 for d in docs)).encode()).hexdigest())
    pkg.status = "awaiting_award"
    if env.result.get("recommended") and not db.scalar(select(Decision).where(
            Decision.project_id == project.id, Decision.decision_type == "award", Decision.status == "pending",
            Decision.subject["package_code"].as_string() == pkg.code)):
        rec = env.result["recommended"]
        db.add(Decision(project_id=project.id, decision_type="award",
                        subject={"package_code": pkg.code, "recommended": rec["vendor"], "run_id": env.run_id,
                                 "summary": f"{pkg.code}: comparison ready. Recommended: {rec['vendor']}.",
                                 "high_risk_vendors": [n for n, l in (labels or {}).items() if l == "HIGH_RISK"]}))
        events.publish("decision.created", {"project_id": project.id, "subject": f"package:{pkg.code}",
                                            "summary": f"{pkg.code}: comparison ready. Recommended: {rec['vendor']}."})
    db.flush()
    _step("LEVELING_DONE", pkg.code, "award card created")
    return run


def ensure_fresh_vendor_checks(db: Session, project: Project, pkg: Package, vendor: str) -> bool:
    """BR-12: vendor checks older than agents.A2.recheck_days are re-run before an award decision."""
    v = db.scalar(select(Vendor).where(Vendor.project_id == project.id, Vendor.name == vendor))
    if v is None or v.assessed_at is None:
        return False
    days = int(runtime_config.get(db, "agents.A2.recheck_days") or 30)
    at = v.assessed_at if v.assessed_at.tzinfo else v.assessed_at.replace(tzinfo=timezone.utc)
    if now() - at <= timedelta(days=days):
        return False
    bid = db.scalar(select(Bid).where(Bid.vendor_name == v.name, Bid.package_id == pkg.id, Bid.status == "open")
                    .order_by(Bid.version.desc()).limit(1))
    if bid is None:
        return False
    run_a2_for_package(db, project, pkg, [bid], trigger="user")
    return True


def on_award_confirmed(db: Session, project: Project, pkg: Package, vendor: str, reason: str | None, user: User) -> None:
    pkg.awarded_vendor, pkg.award_reason, pkg.awarded_at, pkg.status = vendor, reason, now(), "awarded"
    for it in db.scalars(select(Item).where(Item.package_id == pkg.id)):
        it.vendor_name = vendor
        db.add(PassportEvent(project_id=project.id, item_id=it.id, package_id=pkg.id, agent="US", event_type="award_confirmed",
                             summary=f"Award confirmed to {vendor} by {user.name}" + (f": {reason}" if reason else ""),
                             confidence=1.0, status="ok"))
        db.flush()
        chain(db, "AWARD_CONFIRMED", project, item_id=it.id)


# --------------------------------------------------------------------------- item flow
def on_submittal_received(db: Session, project: Project, item: Item, spec: Document, sub: Document, trigger: str = "event") -> AgentRun | None:
    """SUBMITTAL_RECEIVED: A4, then (item graph) A5 -> A7 -> A8. Returns the A4 run."""
    if not IN_GRAPH.get():
        from app.conductor import graphs
        out = graphs.run_item(db, project, item, "submittal", trigger=trigger, spec_id=spec.id, sub_id=sub.id)
        if out is not None:
            return db.get(AgentRun, out["a4_run_id"]) if out.get("a4_run_id") else None
    if not allowed(db, "A4", trigger != "user", project):
        return None
    pkg = db.get(Package, item.package_id) if item.package_id else None
    env = SubmittalAgent().run(_parsed(spec), _parsed(sub), item_code=item.code, category=pkg.category if pkg else "switchgear")
    run = record(db, project, env, f"item:{item.code}", "submittal_reviewed", trigger, item=item, package=pkg,
                 input_hash=hashlib.sha256((spec.sha256 + sub.sha256).encode()).hexdigest())
    ov = env.result["overall"]
    item.submittal_state = {"APPROVED": "approved", "APPROVED_AS_NOTED": "approved", "REVISE_AND_RESUBMIT": "rejected"}.get(ov, "under_review")
    if item.submittal_state == "approved" and item.release_date is None:
        item.release_date = date.today()
    db.flush()
    chain(db, "SUBMITTAL_REVIEWED", project, item_id=item.id)         # -> A5 -> A7
    return run


def on_lead_time_needed(db: Session, project: Project, item: Item, trigger: str = "event", today: date | None = None) -> AgentRun | None:
    """A5, then (item graph) A7 -> A8. Returns the A5 run."""
    if not IN_GRAPH.get():
        from app.conductor import graphs
        out = graphs.run_item(db, project, item, "lead_time", trigger=trigger, today=today)
        if out is not None:
            return db.get(AgentRun, out["a5_run_id"]) if out.get("a5_run_id") else None
    if not item.category or not allowed(db, "A5", trigger != "user", project):
        return None
    a4 = latest_run(db, project.id, "A4", f"item:{item.code}")
    est = a4.envelope["result"].get("est_resubmittal_days_p50", 0) if a4 and item.submittal_state == "rejected" else 0
    env = LeadTimeAgent().run(item.code, item.category, item.rating_class, item.quoted_lead_time_weeks, item.manufacturer_region,
                              item.po_date, release_date=item.release_date if item.submittal_state == "approved" else None,
                              today=today, est_resubmittal_days=est)
    run = record(db, project, env, f"item:{item.code}", "lead_time_updated", trigger, item=item)
    if env.status != "insufficient_data":
        chain(db, "LEAD_TIME_UPDATED", project, item_id=item.id, today=today.isoformat() if today else None)  # -> A7
    return run


def active_events_for(db: Session, item: Item) -> list[dict]:
    route = set(item.route or [])
    out = []
    for e in db.scalars(select(WatchEventRow).where(WatchEventRow.status != "resolved")):
        if e.location in route:
            d = e.data
            out.append({"id": e.group_id, "status": d["status"], "delay_low": d["expected_delay_days_low"],
                        "delay_high": d["expected_delay_days_high"], "location": e.location})
    return out


def risk_inputs(db: Session, project: Project, item: Item, today: date | None = None) -> RiskInputs | None:
    a5 = latest_run(db, project.id, "A5", f"item:{item.code}")
    if a5 is None or a5.envelope["status"] == "insufficient_data":
        return None
    r = a5.envelope["result"]
    lane = next((l for l in load_yaml("lanes.yaml")["lanes"] if l["code"] == item.lane_code), None)
    return RiskInputs(item_code=item.code, required_on_site=item.required_on_site, total_float_days=item.total_float_days,
                      lead_weeks={**r["weeks"], "method": r["method"]}, submittal_state=item.submittal_state,
                      release_date=item.release_date, ship_mode=item.ship_mode or "road", lane_code=item.lane_code,
                      sea_base_days=lane["base_transit_days"] if lane else None, is_import=item.is_import,
                      events=active_events_for(db, item), today=today)


def on_risk_needed(db: Session, project: Project, item: Item, what_if: dict | None = None, trigger: str = "event",
                   today: date | None = None) -> Envelope | None:
    """A7 (what-if runs are pure computation and never chain); then (item graph) A8 when the late chance is high."""
    if not what_if and not IN_GRAPH.get():
        from app.conductor import graphs
        out = graphs.run_item(db, project, item, "risk", trigger=trigger, today=today)
        if out is not None:
            r = db.get(AgentRun, out["a7_run_id"]) if out.get("a7_run_id") else None
            return Envelope.model_validate(r.envelope) if r is not None else None
    if not allowed(db, "A7", trigger != "user", project):
        return None
    inp = risk_inputs(db, project, item, today)
    if inp is None:
        return None
    env = DeliveryRiskAgent().run(inp, what_if=what_if)
    if what_if:                                             # what-if runs are not stamped on the passport
        return env
    from app.persist import write_route
    write_route(db, item)
    record(db, project, env, f"item:{item.code}", "risk_updated", trigger, item=item)
    events.publish("risk.updated", {"project_id": project.id, "subject": f"item:{item.code}", "summary": env.summary})
    if env.status == "ok":
        chain(db, "RISK_UPDATED", project, item_id=item.id, p_late=env.result["p_late"])       # -> A8 when high
    return env


def on_risk_updated(db: Session, project: Project, item: Item, payload: dict) -> None:
    thr = float(runtime_config.get(db, "agents.A8.trigger_p_late"))
    if payload.get("p_late", 0) >= thr and latest_run(db, project.id, "A8", f"item:{item.code}") is None:
        on_alternatives_needed(db, project, item)


def on_alternatives_needed(db: Session, project: Project, item: Item, trigger: str = "event") -> AgentRun | None:
    if not allowed(db, "A8", trigger != "user", project) or not runtime_config.get(db, "features.alternatives"):
        return None
    spec = db.scalar(select(Document).where(Document.package_id == item.package_id, Document.kind == "spec")) if item.package_id else None
    if spec is None:
        return None
    lib = [(_parsed(d), d.meta or {}) for d in db.scalars(select(Document).where(Document.project_id == project.id, Document.kind == "datasheet"))]
    pkg = db.get(Package, item.package_id)
    env = AlternativesAgent().run(item.code, _parsed(spec), lib, category=pkg.category, bench_category=item.category or "MV switchgear",
                                  rating=item.rating_class)
    return record(db, project, env, f"item:{item.code}", "alternatives_found", trigger, item=item, package=pkg)


# --------------------------------------------------------------------------- Global Watch
def watch_items(db: Session, project: Project) -> list[dict]:
    return [{"code": i.code, "route": i.route or [], "plant_city": i.origin_city}
            for i in db.scalars(select(Item).where(Item.project_id == project.id))]


def on_watch_poll(db: Session, project: Project, providers: list | None = None, trigger: str = "event") -> Envelope | None:
    if not allowed(db, "A6", trigger != "user", project) or not runtime_config.get(db, "features.global_watch"):
        return None
    providers = providers or [DemoFeedProvider()]
    items = watch_items(db, project)
    wanted = {p for it in items for p in it["route"]} | {it["plant_city"] for it in items if it["plant_city"]}
    aliases = [a for p in points() if p["name"] in wanted for a in p["aliases"]]
    since = now() - timedelta(hours=24)
    arts = []
    for pr in providers:
        try:
            arts += pr.fetch(aliases, since)
        except Exception as e:                                       # a failing feed must not stop the watch
            _step("WATCH_POLL", pr.name, f"error: {e}")
    env = GlobalWatchAgent().run(arts, items)
    record(db, project, env, "watch", "watch_polled", trigger)
    owner = db.get(User, project.created_by)
    dedup_h = int(runtime_config.get(db, "alerts.dedup_hours"))
    for e in env.result["events"]:
        row = db.scalar(select(WatchEventRow).where(WatchEventRow.group_id == e["group_id"]))
        was_resolved = row is not None and row.status == "resolved"
        if row is None:                         # world events are shared by all projects: insert race-safely
            try:
                with db.begin_nested():
                    row = WatchEventRow(group_id=e["group_id"], location=e["location"], category=e["category"],
                                        severity_final=e["severity_final"], status=e["status"], data=e)
                    db.add(row)
            except IntegrityError:
                row = db.scalar(select(WatchEventRow).where(WatchEventRow.group_id == e["group_id"]))
        if row is not None:
            row.severity_final, row.status, row.data = e["severity_final"], e["status"], e
        db.flush()
        if e["status"] == "resolved" and not was_resolved:
            for al in db.scalars(select(Alert).where(Alert.group_id == e["group_id"], Alert.status != "resolved")):
                al.status = "resolved"
                if owner:
                    notify.send_email(owner.email, f"All clear: {e['location']}", f"{e['message']} Status: resolved.")
        if not e["alert_channels"] or e["status"] == "resolved":
            continue
        recent = db.scalar(select(Alert).where(Alert.group_id == e["group_id"], Alert.project_id == project.id,
                                               Alert.severity >= e["severity_final"]))
        if recent and recent.created_at.replace(tzinfo=timezone.utc) > now() - timedelta(hours=dedup_h):
            continue
        al = Alert(project_id=project.id, group_id=e["group_id"], severity=e["severity_final"], message=e["message"],
                   channels=e["alert_channels"], affected_items=e["affected_items"])
        db.add(al)
        db.flush()
        events.publish("alert.created", {"project_id": project.id, "subject": e["group_id"], "summary": e["message"]})
        if owner:
            chans = set(owner.notify_channels or ["dashboard", "email"]) | ({"email", "sms"} if e["severity_final"] >= 8 else set())
            vals = {"severity": e["severity_final"], "location": e["location"], "message": e["message"]}
            if "email" in e["alert_channels"] and "email" in chans:
                notify.send_email(owner.email, *runtime_config.render_template(db, "alert_v1", vals))
            sms_text = runtime_config.render_template(db, "alert_sms_v1", vals)[1]
            if "sms" in e["alert_channels"] and owner.phone and runtime_config.get(db, "features.sms"):
                notify.send_sms(owner.phone, sms_text)
            if "voice" in e["alert_channels"] and owner.phone and runtime_config.get(db, "features.voice"):
                notify.place_call(owner.phone, sms_text)
        for code in e["affected_items"]:                              # WATCH_EVENT_CONFIRMED -> A7
            it = db.scalar(select(Item).where(Item.project_id == project.id, Item.code == code))
            if it:
                emit(db, "WATCH_EVENT_CONFIRMED", project, item_id=it.id, group_id=e["group_id"])
    db.flush()
    return env


# --------------------------------------------------------------------------- beat
def tick(db: Session, at: datetime | None = None) -> dict:
    """Called every minute by the scheduler: deadlines, and the daily risk refresh."""
    at = at or now()
    done = {"unsealed": [], "risk_refreshed": 0}
    for pkg in db.scalars(select(Package).where(Package.status == "open", Package.deadline.is_not(None))):
        dl = pkg.deadline if pkg.deadline.tzinfo else pkg.deadline.replace(tzinfo=timezone.utc)
        if dl <= at:
            pkg.status = "closing"                                    # claimed: not picked up twice
            emit(db, "BID_DEADLINE_PASSED", db.get(Project, pkg.project_id), package_id=pkg.id)
            done["unsealed"].append(pkg.code)
    db.commit()
    from app.conductor.outbox import sweep
    done["swept"] = sweep(db)
    return done


def purge_retention(db: Session) -> int:
    """NFR-06 / 22.5: delete analytics older than ANALYTICS_RETENTION_DAYS (default 180)."""
    import os
    from app.models import UsageEvent
    cutoff = now() - timedelta(days=int(os.getenv("ANALYTICS_RETENTION_DAYS", "180")))
    n = db.query(UsageEvent).filter(UsageEvent.at < cutoff).delete()
    db.commit()
    return n


def _marker(db: Session, scope: str, scope_id: str | None, key: str) -> SettingRow:
    row = db.scalar(select(SettingRow).where(SettingRow.scope == scope, SettingRow.scope_id == scope_id, SettingRow.key == key))
    if row is None:
        row = SettingRow(scope=scope, scope_id=scope_id, key=key, value=None)
        db.add(row)
        db.flush()
    return row


def _local(at: datetime, tz: str | None) -> datetime:
    try:
        return at.astimezone(ZoneInfo(tz or "Asia/Kolkata"))
    except Exception:
        return at.astimezone(ZoneInfo("Asia/Kolkata"))


def daily_tick(db: Session, at: datetime | None = None) -> int:
    """DAILY_TICK (06:00 local): A7 for all open items. Runs at most once per local date, so the in-process
    scheduler and Celery beat can both call it safely."""
    at = at or now()
    day = _local(at, get_settings_tz()).date().isoformat()
    mark = _marker(db, "global", None, "conductor.daily_tick")
    if mark.value == day:
        return 0
    mark.value, mark.updated_at = day, now()
    db.commit()
    purge_retention(db)
    n = 0
    for it in db.scalars(select(Item).where(Item.status == "open", Item.required_on_site.is_not(None))):
        if on_risk_needed(db, db.get(Project, it.project_id), it):
            n += 1
    db.commit()
    return n


def get_settings_tz() -> str:
    from app.config import get_settings
    return get_settings().timezone


# --------------------------------------------------------------------------- weekly digest (UJ-15)
def weekly_digest(db: Session, project: Project, at: datetime | None = None) -> tuple[str, str]:
    """What changed since last week, what needs the user, top 5 risks. Plain words (principle 5)."""
    at = at or now()
    since = at - timedelta(days=7)
    runs = list(db.scalars(select(AgentRun).where(AgentRun.project_id == project.id, AgentRun.started_at >= since)))
    pending = list(db.scalars(select(Decision).where(Decision.project_id == project.id, Decision.status == "pending")))
    alerts = list(db.scalars(select(Alert).where(Alert.project_id == project.id, Alert.created_at >= since)))
    items = list(db.scalars(select(Item).where(Item.project_id == project.id)))
    risks = []
    for it in items:
        r = latest_run(db, project.id, "A7", f"item:{it.code}")
        if r and r.envelope and r.envelope.get("status") == "ok":
            res = r.envelope["result"]
            risks.append((res.get("rank_score", res["p_late"]), it, res["p_late"]))
    risks.sort(key=lambda x: -x[0])
    on_track = sum(1 for _, _, p in risks if p < 0.2)
    lines = [f"Weekly summary for {project.name}", "", "What changed since last week:"]
    by_agent: dict[str, int] = {}
    for r in runs:
        by_agent[r.agent] = by_agent.get(r.agent, 0) + 1
    lines += [f"- {a.split('_', 1)[-1].replace('_', ' ')}: {n} update(s)" for a, n in sorted(by_agent.items())] or ["- No changes."]
    if alerts:
        lines.append(f"- {len(alerts)} new alert(s) from Global Watch.")
    lines += ["", f"Needs you ({len(pending)}):"]
    lines += [f"- {(d.subject or {}).get('summary') or d.decision_type}" for d in pending[:10]] or ["- Nothing is waiting for you."]
    lines += ["", "Top risks:"]
    lines += [f"- {it.code} {it.name}: {round(p * 100)}% chance of being late" for _, it, p in risks[:5]] or ["- No risk results yet."]
    lines += ["", f"{on_track} item(s) on track."]
    return f"Procurement Desk weekly summary: {project.name}", "\n".join(lines)


def maybe_send_digests(db: Session, at: datetime | None = None, force: bool = False) -> int:
    """Monday 08:00 in each project's time zone; once per ISO week per project."""
    from app.notify import service as notify_service
    at = at or now()
    n = 0
    for p in db.scalars(select(Project).where(Project.archived.is_(False))):
        local = _local(at, p.timezone)
        if not force and not (local.weekday() == 0 and local.hour == 8):
            continue
        week = f"{local.isocalendar().year}-W{local.isocalendar().week:02d}"
        mark = _marker(db, "project", p.id, "digest.last_week")
        if mark.value == week:
            continue
        owner = db.get(User, p.created_by)
        if owner is None or owner.status != "active":
            continue
        subj, body = weekly_digest(db, p, at)
        notify_service.send_email(owner.email, subj, body)
        mark.value, mark.updated_at = week, now()
        n += 1
    db.commit()
    return n


# --------------------------------------------------------------------------- other 8.4 events
def on_submittal_event(db: Session, project: Project, item: Item | None, payload: dict) -> None:
    """SUBMITTAL_RECEIVED from A1 / upload: payload {item_id, spec_document_id, submittal_document_id}."""
    if item is None:
        return
    spec, sub = db.get(Document, payload.get("spec_document_id")), db.get(Document, payload.get("submittal_document_id"))
    if spec is not None and sub is not None:
        on_submittal_received(db, project, item, spec, sub)


def on_schedule_updated(db: Session, project: Project, item: Item | None, payload: dict) -> None:
    """SCHEDULE_UPDATED: re-link the item (aliases, route) and run A7 for it (its date or float changed)."""
    from app.persist import record_alias, write_route
    if item is None:
        return
    write_route(db, item)
    if item.name:
        record_alias(db, item, item.name, "schedule", source_ref=item.code, confidence=1.0)
    on_risk_needed(db, project, item)


def on_project_files_uploaded(db: Session, project: Project, payload: dict) -> None:
    """PROJECT_FILES_UPLOADED: files are parsed on upload; here the record linker results are stored
    (owner membership, routes, aliases) for whatever items exist."""
    from app.persist import sync_project
    sync_project(db, project)
    durable_step(db, project, "PROJECT_FILES_UPLOADED", "linked", files=payload.get("document_ids", []))


CORRECTABLE_ITEM_FIELDS = {"required_on_site", "total_float_days", "quoted_lead_time_weeks", "category", "rating_class",
                           "manufacturer_region", "ship_mode", "origin_city", "origin_country", "name"}
LEAD_TIME_FIELDS = {"quoted_lead_time_weeks", "category", "rating_class", "manufacturer_region"}


def stale_runs(db: Session, project_id: str) -> set[str]:
    """Runs whose output a user corrected (the correction makes them stale; newer runs replace them)."""
    from app.models import Correction
    ids = {c.run_id for c in db.scalars(select(Correction).where(Correction.run_id.is_not(None)))}
    return {r for r in ids if db.scalar(select(AgentRun.id).where(AgentRun.id == r, AgentRun.project_id == project_id))}


def on_user_correction(db: Session, project: Project, payload: dict) -> dict:
    """USER_CORRECTION: the correction row is already stored; apply it where it is an input (item fields),
    stamp the passport, mark the corrected run stale and re-run the agents downstream of it."""
    from app.models import Correction
    c = db.get(Correction, payload["correction_id"])
    if c is None:
        return {"rerun": []}
    run = db.get(AgentRun, c.run_id) if c.run_id else None
    item: Item | None = None
    pkg: Package | None = None
    if c.object_table == "items":
        item = db.get(Item, c.object_id)
        if item is not None and c.field in CORRECTABLE_ITEM_FIELDS:
            val = c.new_value
            if c.field == "required_on_site" and isinstance(val, str):
                val = date.fromisoformat(val)
            setattr(item, c.field, val)
            db.flush()
    if run is not None and item is None and run.subject_key and run.subject_key.startswith("item:"):
        item = db.scalar(select(Item).where(Item.project_id == project.id, Item.code == run.subject_key[5:]))
    if run is not None and run.subject_key and run.subject_key.startswith("package:"):
        pkg = db.scalar(select(Package).where(Package.project_id == project.id, Package.code == run.subject_key[8:]))
    db.add(PassportEvent(project_id=project.id, item_id=item.id if item else None, package_id=pkg.id if pkg else None, agent="US",
                         event_type="user_correction", confidence=1.0, status="ok", run_id=c.run_id if run else None,
                         summary=f"Correction to {c.object_table}.{c.field}: {c.old_value!r} -> {c.new_value!r}"
                                 + (f" ({c.comment})" if c.comment else "") + ("; earlier result marked stale" if run else "")))
    db.flush()
    rerun: list[str] = []
    agent = (run.agent[:2] if run else None) or ("A5" if c.field in LEAD_TIME_FIELDS else "A7" if item else None)
    if item is not None and (agent in ("A4", "A5") or c.field in LEAD_TIME_FIELDS):
        if on_lead_time_needed(db, project, item):
            rerun += ["A5", "A7"]
    elif item is not None and agent in ("A7", "A8") or (item is not None and c.object_table == "items"):
        if on_risk_needed(db, project, item):
            rerun.append("A7")
    elif pkg is not None and agent in ("A2", "A3"):
        if run_a3(db, project, pkg):
            rerun.append("A3")
    durable_step(db, project, "USER_CORRECTION", "rerun " + (",".join(rerun) or "none"), correction_id=c.id)
    return {"rerun": rerun}

