"""Write each agent's output into the normalised spec tables (section 7.4-7.5).

The 8.1 envelope stays the contract and is still stored whole in `agent_runs.envelope`; this module also
writes the rows the spec names so they can be queried, joined and audited one by one. Called by
`conductor.workflow.record()` for every stored run. All writes are additive (new rows per run), so the
history of every assessment, leveling, review, prediction and simulation is kept.
"""
from __future__ import annotations

import logging
import re
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.base import Envelope
from app.models import (AgentRun, AlternativeRow, Document, Extraction, GeoPoint, Item, ItemAlias, LeadTimePrediction, LevelingLine,
                        LevelingRun, Package, Project, ProjectMember, RequirementCheck, RiskRun, RouteRow, SubmittalReview, Vendor,
                        VendorAssessment, VendorContact)

log = logging.getLogger("persist")


def _date(s) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _sources(env: Envelope, ids) -> list[dict]:
    by_id = {s.get("id"): s for s in env.sources}
    return [by_id[i] for i in (ids or []) if i in by_id]


def _src(env: Envelope, sid) -> dict | None:
    got = _sources(env, [sid]) if sid else []
    return got[0] if got else None


def _model_name(env: Envelope) -> str:
    return (env.run_meta.models or ["rules"])[0]


def persist_envelope(db: Session, project: Project, env: Envelope, run: AgentRun, item: Item | None = None,
                     package: Package | None = None) -> None:
    """Dispatch on the agent code. Never raises: a persistence problem must not lose the agent run itself."""
    code = env.agent[:2]
    fn = {"A2": _a2, "A3": _a3, "A4": _a4, "A5": _a5, "A7": _a7, "A8": _a8}.get(code)
    if fn is None or env.status == "failed":
        return
    try:
        with db.begin_nested():
            fn(db, project, env, run, item, package)
    except Exception:
        log.exception("could not persist %s run %s into the normalised tables", env.agent, run.id)


# ------------------------------------------------------------------------------------------------ A2
def _a2(db, project, env, run, item, package):
    r = env.result
    v = db.scalar(select(Vendor).where(Vendor.project_id == project.id, Vendor.name == r["vendor"]))
    if v is None:
        return
    db.add(VendorAssessment(vendor_id=v.id, package_id=package.id if package else None, label=r["label"],
                            rule_reasons=[x.get("code") for x in r.get("reasons", [])], ml_score=r.get("ml_risk_score"),
                            checks_completed_pct=r.get("checks_completed_pct"), next_steps=r.get("next_steps") or [], run_id=run.id))
    ident = r.get("identity") or {}
    email, phone, contact = ident.get("email"), ident.get("phone"), ident.get("contact_person")
    if email or phone:
        exists = db.scalar(select(VendorContact).where(VendorContact.vendor_id == v.id, VendorContact.email == email,
                                                       VendorContact.phone == phone))
        if exists is None:
            db.add(VendorContact(vendor_id=v.id, name=contact, email=email, phone=phone))
    db.add(Extraction(agent="A2", schema_name="VendorIdentity", data={"identity": ident, "source_ids": r.get("identity_source_ids", {})},
                      confidence=env.confidence, model=_model_name(env),
                      prompt_version=env.run_meta.prompt_versions.get("a2.extract_identity"), run_id=run.id))


def add_vendor_contact(db: Session, vendor: Vendor, name: str | None, email: str | None, phone: str | None) -> None:
    """Contacts from a bid form or invite (UJ-04)."""
    if not (email or phone):
        return
    if db.scalar(select(VendorContact).where(VendorContact.vendor_id == vendor.id, VendorContact.email == email)) is None:
        db.add(VendorContact(vendor_id=vendor.id, name=name, email=email, phone=phone))


# ------------------------------------------------------------------------------------------------ A3
def _a3(db, project, env, run, item, package):
    r = env.result
    if package is None:
        return
    rec = r.get("recommended") or {}
    lr = LevelingRun(package_id=package.id, status=env.status, recommended_vendor=rec.get("vendor"), recommendation=rec or None,
                     confidence=env.confidence, run_id=run.id)
    db.add(lr)
    db.flush()
    cur = r.get("currency", project.currency)
    for v in r.get("vendors", []):
        adders = {a["scope"]: a for a in v.get("adders", [])}
        anomalies = {a.get("scope") or a.get("description"): a for a in v.get("anomalies", [])}
        for st in v.get("scope_treatment", []):
            ad = adders.get(st["scope"]) or {}
            an = anomalies.get(st["scope"])
            db.add(LevelingLine(leveling_run_id=lr.id, vendor=v["vendor"], scope_item=st["scope"], treatment=st["treatment"],
                                quoted_amount=st.get("quoted_amount"), adder_amount=ad.get("amount"), adder_basis=ad.get("basis"),
                                currency=cur, anomaly_flag=(an or {}).get("flag") or ((an or {}).get("label") if an else None),
                                sources=_sources(env, (st.get("source_ids") or []) + (ad.get("source_ids") or []))))
        for c in v.get("conditions", []):
            db.add(LevelingLine(leveling_run_id=lr.id, vendor=v["vendor"], scope_item=c.get("category") or "condition",
                                treatment="condition", currency=cur, sources=_sources(env, c.get("source_ids"))))
        for a in v.get("anomalies", []):
            if (a.get("scope") or a.get("description")) not in {st["scope"] for st in v.get("scope_treatment", [])}:
                db.add(LevelingLine(leveling_run_id=lr.id, vendor=v["vendor"], scope_item=str(a.get("description") or a.get("scope") or "line"),
                                    treatment="included", quoted_amount=a.get("amount"), currency=cur,
                                    anomaly_flag=str(a.get("flag") or a.get("label") or "anomaly")[:40],
                                    sources=_sources(env, a.get("source_ids"))))
        doc_id = (_src(env, v.get("quoted_source_id")) or {}).get("document_id")
        db.add(Extraction(document_id=doc_id if doc_id and db.get(Document, doc_id) else None, agent="A3", schema_name="BidExtraction",
                          data={"vendor": v["vendor"], "quoted_total": v.get("quoted_total"), "adders": v.get("adders", []),
                                "conditions": v.get("conditions", []), "delivery_weeks": v.get("delivery_weeks"),
                                "validity_days": v.get("validity_days"), "scope_treatment": v.get("scope_treatment", [])},
                          confidence=env.confidence, model=_model_name(env),
                          prompt_version=env.run_meta.prompt_versions.get("a3.extract_bid"), run_id=run.id))


# ------------------------------------------------------------------------------------------------ A4
def _a4(db, project, env, run, item, package):
    r = env.result
    sub_id = spec_id = None
    for c in r.get("checks", []):
        sub_id = sub_id or (_src(env, c.get("submittal_source_id")) or {}).get("document_id")
        spec_id = spec_id or (_src(env, c.get("spec_source_id")) or {}).get("document_id")
    rv = SubmittalReview(item_id=item.id if item else None, document_id=sub_id if sub_id and db.get(Document, sub_id) else None,
                         spec_document_id=spec_id if spec_id and db.get(Document, spec_id) else None, overall=r["overall"],
                         counts=r.get("counts"), est_resubmittal_days=r.get("est_resubmittal_days_p50"), run_id=run.id)
    db.add(rv)
    db.flush()
    for c in r.get("checks", []):
        sv, su = _split(c.get("spec"))
        bv, bu = _split(c.get("submittal"))
        db.add(RequirementCheck(review_id=rv.id, req_code=str(c["req_code"]), parameter=c["parameter"], operator=c.get("operator"),
                                spec_value=sv, spec_unit=su, submittal_value=bv, submittal_unit=bu, verdict=c["verdict"],
                                rule_applied=c.get("rule"), spec_source=_src(env, c.get("spec_source_id")),
                                submittal_source=_src(env, c.get("submittal_source_id"))))


_QTY = re.compile(r"^\s*(?:>=|<=|min\.?|max\.?|minimum|maximum)?\s*(-?\d+(?:\.\d+)?)\s*([A-Za-z°%][A-Za-z°%/0-9 ]{0,20})?\s*$", re.I)


def _split(text) -> tuple[str | None, str | None]:
    """'15 kV' -> ('15', 'kV'); anything else is kept whole as the value."""
    if text is None:
        return None, None
    m = _QTY.match(str(text))
    if m:
        return m.group(1), (m.group(2) or "").strip()[:30] or None
    return str(text)[:200], None


# ------------------------------------------------------------------------------------------------ A5
def _a5(db, project, env, run, item, package):
    if item is None:
        return
    r = env.result
    w, d = r.get("weeks") or {}, r.get("dates") or {}
    db.add(LeadTimePrediction(item_id=item.id, p10_weeks=w.get("p10"), p50_weeks=w.get("p50"), p90_weeks=w.get("p90"),
                              p10_date=_date(d.get("p10")), p50_date=_date(d.get("p50")), p90_date=_date(d.get("p90")),
                              method=r.get("method"), model_version=r.get("model_version"), drivers=r.get("drivers"),
                              n_comparables=r.get("n_comparables"), status=env.status, run_id=run.id))


# ------------------------------------------------------------------------------------------------ A7
def _a7(db, project, env, run, item, package):
    if item is None or env.status != "ok":
        return
    r = env.result
    a = r.get("arrival") or {}
    db.add(RiskRun(item_id=item.id, p_late=r.get("p_late"), expected_delay_days=r.get("expected_delay_days"),
                   arrival_p10=_date(a.get("p10")), arrival_p50=_date(a.get("p50")), arrival_p90=_date(a.get("p90")),
                   n_sims=r.get("n_sims"), seed=r.get("seed"),
                   inputs={k: r.get(k) for k in ("required_on_site", "start_date", "criticality", "what_if")},
                   drivers=r.get("drivers"), actions=r.get("actions"), rank=r.get("rank_score"), run_id=run.id))


# ------------------------------------------------------------------------------------------------ A8
def _a8(db, project, env, run, item, package):
    if item is None:
        return
    for alt in env.result.get("alternatives", []):
        ds = db.scalar(select(Document).where(Document.project_id == project.id, Document.kind == "datasheet",
                                              Document.filename == alt.get("datasheet")))
        db.add(AlternativeRow(item_id=item.id, product_name=alt.get("product") or "?", manufacturer=alt.get("manufacturer"),
                              datasheet_document_id=ds.id if ds else None, requirements_met=alt.get("requirements_met", 0),
                              requirements_total=alt.get("requirements_total", 0), gaps=alt.get("gaps"),
                              sources=_sources(env, [alt.get("datasheet_source_id")]) or None, run_id=run.id))


# ------------------------------------------------------------------------------------------------ places, routes, aliases
def seed_geo_points(db: Session) -> int:
    """Idempotent: insert any geo point from config/geo_points.yaml (or the console override) that is not yet stored."""
    from app.config import load_yaml
    n = 0
    for p in load_yaml("geo_points.yaml").get("points", []):
        code = p.get("code") or p["name"]
        row = db.get(GeoPoint, code)
        if row is None:
            db.add(GeoPoint(code=code, name=p["name"], kind=p.get("kind", "port"), lat=float(p["lat"]), lon=float(p["lon"]),
                            aliases=p.get("aliases") or []))
            n += 1
    db.flush()
    return n


def _code_of(name: str) -> str | None:
    from app.config import load_yaml
    for p in load_yaml("geo_points.yaml").get("points", []):
        if name == p["name"] or name.lower() in [a.lower() for a in p.get("aliases", [])]:
            return p.get("code") or p["name"]
    return None


def write_route(db: Session, item: Item) -> RouteRow | None:
    """routes.legs = ordered [{from, to, mode, points}] from the item's canonical route."""
    if not item.route or len(item.route) < 2:
        return None
    legs = []
    for a, b in zip(item.route, item.route[1:]):
        legs.append({"from": a, "to": b, "mode": item.ship_mode or "road", "points": [c for c in (_code_of(a), _code_of(b)) if c]})
    row = db.scalar(select(RouteRow).where(RouteRow.item_id == item.id))
    if row is None:
        row = RouteRow(item_id=item.id, legs=legs)
        db.add(row)
    else:
        row.legs = legs
    db.flush()
    return row


def record_alias(db: Session, item: Item, alias: str, source: str, source_ref: str | None = None,
                 confidence: float | None = None, confirmed: bool = False) -> ItemAlias:
    """Record-linker output (UJ-02 step 5). A user's yes on a confirm_match card sets confirmed_by_user."""
    row = db.scalar(select(ItemAlias).where(ItemAlias.item_id == item.id, ItemAlias.alias == alias, ItemAlias.source == source))
    if row is None:
        row = ItemAlias(item_id=item.id, alias=alias, source=source, source_ref=source_ref, match_confidence=confidence)
        db.add(row)
    if confirmed:
        row.confirmed_by_user = True
    db.flush()
    return row


def ensure_owner(db: Session, project: Project) -> None:
    if db.get(ProjectMember, (project.id, project.created_by)) is None:
        db.add(ProjectMember(project_id=project.id, user_id=project.created_by, role="owner"))
        db.flush()


def sync_project(db: Session, project: Project) -> None:
    """Owner membership, routes and schedule/log aliases for every item of a project (idempotent)."""
    ensure_owner(db, project)
    for it in db.scalars(select(Item).where(Item.project_id == project.id)):
        write_route(db, it)
        if it.name:
            record_alias(db, it, it.name, "schedule", source_ref=it.code, confidence=1.0)
