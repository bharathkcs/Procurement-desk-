"""Document ingestion, the demo project loader and the per-project Ask-why index."""
from __future__ import annotations

import csv
import hashlib
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.a1_intake.files import UploadRejected, check_files
from app.agents.a1_intake.tokens import receipt_number
from app.agents.a6_global_watch.agent import points
from functools import lru_cache

from app.config import REPO_ROOT, get_settings, load_yaml
from app.storage import storage
from app.conductor import workflow
from app.models import AgentRun, Bid, Document, Item, Package, Project, User
from app.parsing.pdf import parse_pdf
from app.rag.ask import Index
from app.rag.chunking import chunk_document
from app.rag.records import render

KINDS = {"spec", "bid", "submittal", "schedule", "procurement_log", "datasheet", "email_body", "other"}
MIME = {"pdf": "application/pdf", "csv": "text/csv", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "png": "image/png", "jpg": "image/jpeg",
        "txt": "text/plain"}


def ingest_document(db: Session, project: Project, kind: str, filename: str, data: bytes, package: Package | None = None,
                    item: Item | None = None, vendor_name: str | None = None, meta: dict | None = None, trusted_text: bool = False) -> Document:
    s = get_settings()
    if kind not in KINDS:
        raise HTTPException(422, f"Unknown document kind '{kind}'.")
    sha = hashlib.sha256(data).hexdigest()
    existing = db.scalar(select(Document).where(Document.project_id == project.id, Document.sha256 == sha))
    if existing:
        return existing                                           # de-duplicate within the project
    if trusted_text:
        ftype = "txt"
    else:
        try:
            ftype = check_files([(filename, data)], s.max_upload_mb)[0].kind      # content type, size, virus (AC-04.1)
        except UploadRejected as e:
            raise HTTPException(415 if "type" in str(e) else 422, str(e))
        if kind in ("spec", "bid", "submittal", "datasheet") and ftype != "pdf":
            raise HTTPException(415, "Specs, bids, submittals and datasheets must be PDF in this release.")
    storage().put(f"{project.id}/{sha}", data)
    pages, suspicious = None, None
    meta = dict(meta or {})
    if ftype == "pdf":
        parsed = parse_pdf(storage().path(f"{project.id}/{sha}"))
        if parsed.ocr_pages:
            meta["ocr_pages"] = parsed.ocr_pages
        pages, suspicious = len(parsed.pages), [dict(x, document=filename) for x in parsed.suspicious]
    doc = Document(project_id=project.id, package_id=package.id if package else None, item_id=item.id if item else None,
                   kind=kind, filename=filename, mime=MIME.get(ftype, "application/octet-stream"), sha256=sha,
                   storage_key=f"{project.id}/{sha}", pages=pages, suspicious_content=suspicious, vendor_name=vendor_name, meta=meta or None)
    db.add(doc)
    db.flush()
    return doc


@lru_cache(maxsize=256)
def _parse_cached(storage_key: str):
    return parse_pdf(storage().path(storage_key))          # parse cache by content hash (spec 11.5)


def load_parsed(doc: Document):
    """Parse a stored PDF (cached by content hash), restoring the original filename for citations."""
    import copy
    parsed = copy.deepcopy(_parse_cached(doc.storage_key))
    parsed.filename = doc.filename
    for sp in parsed.suspicious:
        sp["document"] = doc.filename
    return parsed


# ------------------------------------------------------------------ demo project
REGION = {"India": "India", "Germany": "Europe", "China": "East Asia", "Korea": "East Asia", "USA": "North America"}  # regions seen in training only
CATEGORY = {"SWG-01": ("MV switchgear", "15kV"), "CH-03": ("Chiller", "500TR"), "TX-02": ("Pad-mount transformer", "2500kVA"),
            "GEN-02": ("Diesel generator", "2MW")}


def canonical_route(route: str) -> list[str]:
    out = []
    for leg in route.split(">"):
        leg = leg.strip()
        p = next((p for p in points() if leg.lower() in [a.lower() for a in p["aliases"]] or leg == p["name"]), None)
        out.append(p["name"] if p else leg)
    return out


def lane_for(route: list[str]) -> str | None:
    for l in load_yaml("lanes.yaml")["lanes"]:
        if all(x in route for x in l["legs"][1:]) and l["legs"][0] in route:
            return l["code"]
    return None


def load_demo_project(db: Session, user: User, today: date | None = None) -> Project:
    """Synthetic sample project from sample_docs/ (UJ-01 'Try the demo project'): bids are in and the
    deadline has passed, so the conductor unseals them, runs A2 and A3 and leaves the award for you."""
    d = REPO_ROOT / "sample_docs"
    proj = Project(name="Data Centre Phase 2 (synthetic demo)", site_city="Chennai", currency="INR", created_by=user.id, is_demo=True)
    db.add(proj)
    db.flush()
    pkg = Package(project_id=proj.id, code="SWG-01", rfq_ref="RFQ-SWG-01", title="MV Switchgear 15 kV", category="switchgear",
                  status="open", deadline=datetime.now(timezone.utc) - timedelta(minutes=1))
    db.add(pkg)
    db.flush()
    log = {r["item_code"]: r for r in csv.DictReader(open(d / "procurement_log.csv"))}
    sched = {r["item_code"]: r for r in csv.DictReader(open(d / "schedule.csv"))}
    for code in sorted(set(log) | set(sched)):
        lg, sc = log.get(code, {}), sched.get(code, {})
        route = canonical_route(lg["route"]) if lg.get("route") else []
        cat, rating = CATEGORY.get(code, (None, None))
        db.add(Item(project_id=proj.id, package_id=pkg.id if code == "SWG-01" else None, code=code,
                    name=lg.get("item_name") or sc.get("activity_name"),
                    required_on_site=date.fromisoformat(sc["required_on_site"]) if sc.get("required_on_site") else None,
                    total_float_days=int(sc["total_float_days"]) if sc.get("total_float_days") else None,
                    origin_country=lg.get("origin_country"), origin_city=lg.get("origin_city"), ship_mode=lg.get("ship_mode"),
                    vendor_name=lg.get("vendor"), category=cat, rating_class=rating,
                    manufacturer_region=REGION.get(lg.get("origin_country", ""), None),
                    quoted_lead_time_weeks=float(lg["quoted_lead_time_weeks"]) if lg.get("quoted_lead_time_weeks") else None,
                    po_date=date.fromisoformat(lg["po_date"]) if lg.get("po_date") else None,
                    submittal_state={"approved": "approved", "rejected_rev0": "rejected"}.get(lg.get("submittal_status", ""), "not_submitted"),
                    release_date=date.fromisoformat(lg["po_date"]) + timedelta(weeks=6) if lg.get("submittal_status") == "approved" else None,
                    route=route, lane_code=lane_for(route), is_import=lg.get("origin_country", "India") != "India"))
    db.flush()
    spec = ingest_document(db, proj, "spec", "spec_26_13_00_MV_switchgear.pdf", (d / "spec_26_13_00_MV_switchgear.pdf").read_bytes(), package=pkg)
    for i, (x, name) in enumerate([("A", "Vendor A Switchgear Pvt Ltd (synthetic)"), ("B", "Vendor B Electricals (synthetic)"),
                                   ("C", "Vendor C Power Systems (synthetic)")], start=1):
        doc = ingest_document(db, proj, "bid", f"bid_vendor_{x}.pdf", (d / f"bid_vendor_{x}.pdf").read_bytes(), package=pkg, vendor_name=name)
        db.add(Bid(package_id=pkg.id, vendor_name=name, source="upload", receipt_no=receipt_number(pkg.code, i, 1), document_ids=[doc.id],
                   received_at=pkg.deadline - timedelta(days=3 - i)))                 # received before the deadline
    for p in sorted((d / "datasheets").glob("*.pdf")):
        ingest_document(db, proj, "datasheet", p.name, p.read_bytes(), meta={"source_url": f"demo://datasheets/{p.name}"})
    db.flush()
    workflow.on_project_files_uploaded(db, proj, {"document_ids": [spec.id]})    # PROJECT_FILES_UPLOADED: owner, routes, aliases
    workflow.on_bid_deadline_passed(db, proj, pkg, actor="demo loader")          # BID_DEADLINE_PASSED -> A2, A3
    swg = db.scalar(select(Item).where(Item.project_id == proj.id, Item.code == "SWG-01"))
    sub = ingest_document(db, proj, "submittal", "submittal_vendor_C.pdf", (d / "submittal_vendor_C.pdf").read_bytes(), package=pkg, item=swg)
    workflow.on_submittal_received(db, proj, swg, spec, sub)                     # SUBMITTAL_RECEIVED -> A4 -> A5 -> A7 (-> A8)
    for it in db.scalars(select(Item).where(Item.project_id == proj.id, Item.code != "SWG-01")):
        workflow.on_lead_time_needed(db, proj, it, today=today)                  # items already on order
    workflow.on_watch_poll(db, proj)                                             # demo feed
    return proj


# ------------------------------------------------------------------ Ask why index
_INDEX: dict[str, tuple[str, Index]] = {}


def project_index(db: Session, project: Project) -> Index:
    runs = list(db.scalars(select(AgentRun).where(AgentRun.project_id == project.id).order_by(AgentRun.started_at)))
    docs = list(db.scalars(select(Document).where(Document.project_id == project.id, Document.mime == "application/pdf")))
    key = hashlib.sha256(("|".join(r.id for r in runs) + "|" + "|".join(d.id for d in docs)).encode()).hexdigest()
    hit = _INDEX.get(project.id)
    if hit and hit[0] == key:
        return hit[1]
    latest: dict[tuple, AgentRun] = {}
    for r in runs:
        latest[(r.agent, r.subject_key)] = r
    chunks = []
    for d in docs:
        chunks += chunk_document(load_parsed(d), d.id, {"kind": d.kind, "document_id": d.id, "package_id": d.package_id,
                                                         "item_id": d.item_id, "vendor": d.vendor_name})
    for r in latest.values():
        if not r.envelope:
            continue
        for c in render(r.envelope):
            c.meta["subject"] = r.subject_key
            kind, _, val = (r.subject_key or "").partition(":")
            if kind == "vendor" and val:
                c.meta["vendor"] = val
            chunks.append(c)
    idx = _build_index(project, chunks)
    _INDEX[project.id] = (key, idx)
    return idx


def _build_index(project: Project, chunks: list) -> Index:
    """Persist the chunks (spec 7.4 / 10.2) and build the retrieval index. Stable embeddings (bge-m3, hashing) are
    reused from the chunks table by text hash; persistence problems never stop Ask why from answering."""
    import logging

    from sqlalchemy.orm import sessionmaker

    from app.db import get_engine
    from app.rag import store
    from app.rag.embed import make_embedder
    embedder = make_embedder()
    engine = get_engine()
    factory = sessionmaker(engine, expire_on_commit=False)
    texts = [c.text for c in chunks]
    vecs = None
    row_ids = [store.row_id(project.id, c.id) for c in chunks]
    try:
        with factory() as s:
            if getattr(embedder, "stable", False) and texts:
                vecs, _ = store.embed_with_cache(s, embedder, texts)
            store.sync_chunks(s, project.id, chunks, vecs, embedder.name, persist_vectors=getattr(embedder, "stable", False))
            s.commit()
    except Exception:
        logging.getLogger("rag").exception("could not persist chunks for project %s", project.id)
    return Index(chunks, embeddings=vecs, embedder=embedder, row_ids=row_ids, project_id=project.id,
                 session_factory=factory, pg=engine.dialect.name == "postgresql")
