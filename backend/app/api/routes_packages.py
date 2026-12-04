"""Bid links and portal (UJ-03, UJ-04), bids, vendors (UJ-07), leveling (UJ-08), clarifications, decisions."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import runtime_config, services
from app.agents.a1_intake.files import UploadRejected, check_files
from app.agents.a1_intake.tokens import hash_token, new_token, receipt_number
from app.api.common import own_package, own_project
from app.conductor import events, workflow
from app.db import get_session
from app.deps import current_user
from app.models import Bid, Clarification, Decision, Document, Invite, Package, Project, User, Vendor, VendorCheck, now
from app.notify import service as notify

router = APIRouter(prefix="/api/v1")


def _utc(dt: datetime | None) -> datetime | None:
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


# ------------------------------------------------------------------ invites (UJ-03)
class VendorIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    email: EmailStr


class InvitesIn(BaseModel):
    vendors: list[VendorIn]
    deadline: datetime
    grace_hours: int = Field(default=0, ge=0, le=72)
    message: str | None = None


_TOKENS: dict[str, str] = {}      # invite_id -> raw token, kept in memory only until "send" (never persisted)


def invite_out(i: Invite) -> dict:
    return {"id": i.id, "vendor": i.vendor_name, "email": i.email, "status": i.status, "sent_at": i.sent_at, "opened_at": i.opened_at,
            "submitted_at": i.submitted_at, "expires_at": i.expires_at, "reminded_at": i.reminded_at}


def _email_for(db: Session, pkg: Package, inv: Invite, link: str, user: User) -> tuple[str, str]:
    fmt = {"rfq_ref": pkg.rfq_ref, "title": pkg.title, "deadline": _utc(pkg.deadline).strftime("%d %b %Y %H:%M UTC"),
           "vendor": inv.vendor_name, "link": link, "sender": user.name}
    return (runtime_config.get(db, "templates.invite_v1.subject").format(**fmt),     # AC-03.3 subject carries RFQ-...
            runtime_config.get(db, "templates.invite_v1.body").format(**fmt))


@router.post("/packages/{package_id}/invites")
def create_invites(package_id: str, body: InvitesIn, request: Request, user: User = Depends(current_user),
                   db: Session = Depends(get_session)):
    _, pkg = own_package(db, user, package_id)
    if not runtime_config.get(db, "features.bid_links"):
        raise HTTPException(403, "Bid links are turned off by the administrator.")
    pkg.deadline, pkg.grace_hours, pkg.status = body.deadline, body.grace_hours, "open"
    out = []
    for v in body.vendors:
        tok, h = new_token()
        inv = Invite(package_id=pkg.id, vendor_name=v.name, email=str(v.email).lower(), token_hash=h,
                     expires_at=_utc(body.deadline) + timedelta(hours=body.grace_hours))
        db.add(inv)
        db.flush()
        _TOKENS[inv.id] = tok
        link = f"{str(request.base_url).rstrip('/')}/b/{tok}"
        subj, text = _email_for(db, pkg, inv, link, user)
        out.append({**invite_out(inv), "preview": {"subject": subj, "body": text}, "link": link})
    db.commit()
    return out


@router.post("/packages/{package_id}/invites/send")
def send_invites(package_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    _, pkg = own_package(db, user, package_id)
    sent = []
    for inv in db.scalars(select(Invite).where(Invite.package_id == pkg.id, Invite.status == "created")):
        tok = _TOKENS.pop(inv.id, None)
        if tok is None:                       # token lost (restart): issue a fresh one; the old hash is replaced
            tok, inv.token_hash = new_token()
        subj, text = _email_for(db, pkg, inv, f"{str(request.base_url).rstrip('/')}/b/{tok}", user)
        notify.send_email(inv.email, subj, text)
        inv.status, inv.sent_at = "invited", now()
        sent.append(inv.vendor_name)
    db.commit()
    return {"sent": sent}


@router.get("/packages/{package_id}/invites")
def list_invites(package_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    _, pkg = own_package(db, user, package_id)
    return [invite_out(i) for i in db.scalars(select(Invite).where(Invite.package_id == pkg.id))]


@router.post("/invites/{invite_id}/remind")
def remind(invite_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    inv = db.get(Invite, invite_id)
    if inv is None:
        raise HTTPException(404, "Invite not found.")
    _, pkg = own_package(db, user, inv.package_id)
    if inv.status in ("submitted", "updated", "declined"):
        raise HTTPException(409, "This vendor has already responded.")
    notify.send_email(inv.email, *runtime_config.render_template(db, "reminder_v1", {
        "rfq_ref": pkg.rfq_ref, "title": pkg.title, "deadline": f"{_utc(pkg.deadline):%d %b %Y %H:%M UTC}", "vendor": inv.vendor_name, "sender": user.name}))
    inv.reminded_at = now()
    db.commit()
    return invite_out(inv)


# ------------------------------------------------------------------ public portal (UJ-04)
def _invite_by_token(db: Session, token: str) -> tuple[Invite, Package]:
    inv = db.scalar(select(Invite).where(Invite.token_hash == hash_token(token)))
    if inv is None:
        raise HTTPException(404, "This bid link is not valid.")
    return inv, db.get(Package, inv.package_id)


def _closed(inv: Invite) -> bool:
    return _utc(inv.expires_at) is not None and now() > _utc(inv.expires_at)


@router.get("/portal/{token}")
def portal(token: str, db: Session = Depends(get_session)):
    inv, pkg = _invite_by_token(db, token)
    if inv.opened_at is None:
        inv.opened_at = now()
        if inv.status in ("created", "invited"):
            inv.status = "opened"
        db.commit()
    proj = db.get(Project, pkg.project_id)
    specs = db.scalars(select(Document).where(Document.package_id == pkg.id, Document.kind == "spec"))
    from app.config import load_yaml
    scope = [l for l in load_yaml("scope_templates.yaml").get(pkg.category, {}).get("scope_lines", [])]
    shared = db.scalars(select(Clarification).where(Clarification.package_id == pkg.id, Clarification.shared_with_all.is_(True)))
    versions = db.scalars(select(Bid).where(Bid.invite_id == inv.id).order_by(Bid.version))
    return {"project": proj.name, "package": {"code": pkg.code, "rfq_ref": pkg.rfq_ref, "title": pkg.title}, "vendor": inv.vendor_name,
            "deadline": pkg.deadline, "closes_at": inv.expires_at, "closed": _closed(inv),
            "message": "Bidding has closed." if _closed(inv) else None,                                      # AC-04.2
            "spec_files": [{"id": d.id, "filename": d.filename} for d in specs],
            "scope_lines": [{"code": l["code"], "description": l["description"]} for l in scope],
            "clarifications": [{"question": c.question, "answer": c.answer} for c in shared],
            "submissions": [{"version": b.version, "receipt_no": b.receipt_no, "received_at": b.received_at} for b in versions]}


@router.get("/portal/{token}/files/{document_id}")
def portal_file(token: str, document_id: str, db: Session = Depends(get_session)):
    from fastapi.responses import Response

    from app.config import get_settings
    inv, pkg = _invite_by_token(db, token)
    d = db.get(Document, document_id)
    if d is None or d.package_id != pkg.id or d.kind != "spec":          # a link only reaches its own package's spec
        raise HTTPException(404, "File not found.")
    return Response(__import__("app.storage", fromlist=["storage"]).storage().get(d.storage_key), media_type=d.mime,
                    headers={"Content-Disposition": f'attachment; filename="{d.filename}"'})


@router.post("/portal/{token}/submit")
async def portal_submit(token: str, legal_name: str = Form(..., min_length=2), tax_id: str | None = Form(None),
                        contact_person: str = Form(...), phone: str = Form(...), total_price: float = Form(..., gt=0),
                        currency: str = Form("INR"), delivery_weeks: float = Form(..., gt=0), validity_days: int = Form(..., gt=0),
                        scope: str = Form("{}"), files: list[UploadFile] = File(default=[]), db: Session = Depends(get_session)):
    inv, pkg = _invite_by_token(db, token)
    if _closed(inv) or pkg.status not in ("open", "draft"):
        raise HTTPException(403, "Bidding has closed.")                                                     # AC-04.2
    try:
        scope_v = json.loads(scope)
    except json.JSONDecodeError:
        raise HTTPException(422, "Scope checklist is not valid.")
    for k, v in scope_v.items():
        if v.get("treatment") not in ("included", "excluded", "priced_separately") or (
                v["treatment"] == "priced_separately" and not isinstance(v.get("amount"), (int, float))):
            raise HTTPException(422, f"Scope line '{k}': choose Included, Excluded or Priced separately with an amount.")
    raw = [(f.filename or "file", await f.read()) for f in files]
    try:
        safe = check_files(raw)                                     # type by content, size, zip safety, virus scan
    except UploadRejected as e:
        raise HTTPException(422, str(e))
    proj = db.get(Project, pkg.project_id)
    doc_ids = []
    for sf in safe:
        kind = "bid" if sf.kind == "pdf" else "other"
        d = services.ingest_document(db, proj, kind, sf.name, sf.data, package=pkg, vendor_name=inv.vendor_name)
        doc_ids.append(d.id)
    prev = db.scalar(select(Bid).where(Bid.invite_id == inv.id).order_by(Bid.version.desc()).limit(1))
    version = (prev.version + 1) if prev else 1
    if not any(sf.kind == "pdf" for sf in safe):           # form-only bid: the declared form becomes the evidence document
        pdf = form_pdf(inv.vendor_name, pkg, legal_name, total_price, currency, delivery_weeks, validity_days, scope_v)
        d = services.ingest_document(db, proj, "bid", f"bid_form_{pkg.code}_{inv.id[:6]}_v{version}.pdf", pdf, package=pkg, vendor_name=inv.vendor_name)
        doc_ids.append(d.id)
    idx = len(list(db.scalars(select(Invite).where(Invite.package_id == pkg.id)))) or 1
    form = {"identity": {"legal_name": legal_name, "gstin": tax_id}, "contact_person": contact_person, "phone": phone,
            "total_price": total_price, "currency": currency, "delivery_weeks": delivery_weeks, "validity_days": validity_days, "scope": scope_v}
    bid = Bid(package_id=pkg.id, invite_id=inv.id, vendor_name=inv.vendor_name, source="portal", version=version, status="sealed",
              receipt_no=receipt_number(pkg.code, idx, version), form=form, document_ids=doc_ids)
    db.add(bid)
    inv.status, inv.submitted_at = ("updated" if prev else "submitted"), now()
    db.flush()
    notify.send_email(inv.email, *runtime_config.render_template(db, "receipt_v1", {
        "receipt_no": bid.receipt_no, "rfq_ref": pkg.rfq_ref, "title": pkg.title, "version": version,
        "received_at": f"{bid.received_at:%d %b %Y %H:%M UTC}"}))
    events.publish("bid.received", {"project_id": proj.id, "subject": f"package:{pkg.code}",
                                    "summary": f"{inv.vendor_name} submitted version {version}"})           # BID_RECEIVED
    db.commit()
    return {"receipt_no": bid.receipt_no, "version": version, "received_at": bid.received_at, "files": [s.name for s in safe]}


def form_pdf(vendor: str, pkg: Package, legal_name: str, total: float, currency: str, weeks: float, validity: int, scope: dict) -> bytes:
    """Render the vendor's bid-link form as a PDF whose wording the leveling rules read (and citations point to)."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    from app.config import load_yaml
    from app.trust.numbers import fmt_inr
    desc = {l["code"]: l["description"] for l in load_yaml("scope_templates.yaml").get(pkg.category, {}).get("scope_lines", [])}

    def indian(x: float) -> str:
        s = f"{int(round(x))}"
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:]); head = head[:-2]
        return ",".join(([head] if head else []) + parts + [tail]) if (head or parts) else tail
    lines = [f"Quotation - {vendor}", f"Submitted through the bid link for {pkg.rfq_ref} by {legal_name}.",
             f"Total price: {currency if currency != 'INR' else 'INR'} {indian(total)}",
             f"Delivery {weeks:g} weeks from receipt of approved drawings.", f"Price valid for {validity} days from date of quotation."]
    for code, v in scope.items():
        name = desc.get(code, code.replace("_", " "))
        if v["treatment"] == "included":
            lines.append(f"{name} is included.")
        elif v["treatment"] == "excluded":
            lines.append(f"{name} is not included.")
        else:
            lines.append(f"{name} will be charged separately at Rs {indian(v['amount'])}.")
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 11)
    y = 800
    for ln in lines:
        c.drawString(60, y, ln)
        y -= 18
    c.save()
    return buf.getvalue()


class QuestionIn(BaseModel):
    question: str = Field(min_length=5, max_length=2000)


@router.post("/portal/{token}/question")
def portal_question(token: str, body: QuestionIn, db: Session = Depends(get_session)):
    inv, pkg = _invite_by_token(db, token)
    if _closed(inv):
        raise HTTPException(403, "Bidding has closed.")
    c = Clarification(package_id=pkg.id, invite_id=inv.id, question=body.question)
    db.add(c)
    db.add(Decision(project_id=pkg.project_id, decision_type="clarification",
                    subject={"package_code": pkg.code, "clarification_id": None, "summary": f"{inv.vendor_name} asked: {body.question[:120]}"}))
    db.flush()
    db.commit()
    return {"id": c.id, "status": "received"}


# ------------------------------------------------------------------ bids
@router.get("/packages/{package_id}/bids")
def list_bids(package_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    """A1 output. Sealed bids show who and when, never contents (AC-06.1)."""
    _, pkg = own_package(db, user, package_id)
    invites = list(db.scalars(select(Invite).where(Invite.package_id == pkg.id)))
    bids = []
    for b in db.scalars(select(Bid).where(Bid.package_id == pkg.id).order_by(Bid.received_at)):
        late = _utc(pkg.deadline) is not None and _utc(b.received_at) > _utc(pkg.deadline)
        row = {"id": b.id, "vendor": b.vendor_name, "source": b.source, "version": b.version, "status": b.status, "receipt_no": b.receipt_no,
               "received_at": b.received_at, "late": late}
        if b.status == "open":
            row |= {"document_ids": b.document_ids, "form": b.form}
        bids.append(row)
    submitted = {b["vendor"] for b in bids}
    return {"package_code": pkg.code, "deadline": pkg.deadline, "status": pkg.status, "bids": bids,
            "not_yet_submitted": [i.vendor_name for i in invites if i.vendor_name not in submitted and i.status != "declined"],
            "tracker": [invite_out(i) for i in invites]}


class UploadBidIn(BaseModel):
    vendor_name: str


@router.post("/packages/{package_id}/bids/upload")
async def upload_bid(package_id: str, vendor_name: str = Form(...), file: UploadFile = File(...), user: User = Depends(current_user),
                     db: Session = Depends(get_session)):
    """Manual upload of a bid received another way; stored sealed like any other."""
    proj, pkg = own_package(db, user, package_id)
    d = services.ingest_document(db, proj, "bid", file.filename or "bid.pdf", await file.read(), package=pkg, vendor_name=vendor_name)
    prev = db.scalar(select(Bid).where(Bid.package_id == pkg.id, Bid.vendor_name == vendor_name).order_by(Bid.version.desc()).limit(1))
    v = (prev.version + 1) if prev else 1
    b = Bid(package_id=pkg.id, vendor_name=vendor_name, source="upload", version=v, receipt_no=receipt_number(pkg.code, 0, v),
            document_ids=[d.id], status="open" if pkg.unsealed_at else "sealed")
    db.add(b)
    db.commit()
    return {"id": b.id, "receipt_no": b.receipt_no, "version": v, "status": b.status}


class OpenEarlyIn(BaseModel):
    reason: str = Field(min_length=3)


@router.post("/packages/{package_id}/open-early")
def open_early(package_id: str, body: OpenEarlyIn, user: User = Depends(current_user), db: Session = Depends(get_session)):
    proj, pkg = own_package(db, user, package_id)
    pkg.opened_early_by = f"{user.name} <{user.email}> at {now():%Y-%m-%d %H:%M UTC}: {body.reason}"     # AC-06.1 logged
    from app.models import AuditLog
    db.add(AuditLog(actor=user.email, action="package.open_early", target=pkg.code, before=None, after=body.reason))
    workflow.on_bid_deadline_passed(db, proj, pkg, actor=user.email)
    db.commit()
    return {"status": pkg.status, "opened_early_by": pkg.opened_early_by}


@router.post("/packages/{package_id}/close-now")
def close_now(package_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    """Demo/test helper equal to the deadline passing."""
    proj, pkg = own_package(db, user, package_id)
    pkg.deadline = now() - timedelta(seconds=1)
    for i in db.scalars(select(Invite).where(Invite.package_id == pkg.id)):
        i.expires_at = pkg.deadline
    db.flush()
    workflow.on_bid_deadline_passed(db, proj, pkg, actor=user.email)
    db.commit()
    return {"status": pkg.status}


# ------------------------------------------------------------------ vendors (A2)
def vendor_out(db: Session, v: Vendor, with_checks: bool = False) -> dict:
    out = {"id": v.id, "name": v.name, "label": v.label or "NOT_CHECKED", "ml_risk_score": v.ml_risk_score, "assessed_at": v.assessed_at,
           "gstin": v.gstin, "run_id": v.last_run_id}
    if with_checks:
        out["checks"] = [{"type": c.check_type, "result": c.result, "value": c.value, "evidence": c.evidence_text, "source_name": c.source_name,
                          "source_url": c.source_url, "checked_at": c.checked_at, "provider": c.provider}
                         for c in db.scalars(select(VendorCheck).where(VendorCheck.vendor_id == v.id))]
        if v.last_run_id:
            from app.models import AgentRun
            r = db.get(AgentRun, v.last_run_id)
            out["assessment"] = r.envelope if r else None
    return out


@router.get("/packages/{package_id}/vendors")
def package_vendors(package_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    proj, pkg = own_package(db, user, package_id)
    names = {b.vendor_name for b in db.scalars(select(Bid).where(Bid.package_id == pkg.id))}
    vs = [v for v in db.scalars(select(Vendor).where(Vendor.project_id == proj.id)) if v.name in names]
    known = {v.name for v in vs}
    out = [vendor_out(db, v) for v in vs] + [{"name": n, "label": "NOT_CHECKED"} for n in sorted(names - known)]
    order = {"HIGH_RISK": 0, "UNVERIFIED": 1, "VERIFIED": 2, "NOT_CHECKED": 3}
    return sorted(out, key=lambda x: (order.get(x["label"], 9), -(x.get("ml_risk_score") or 0)))


@router.get("/vendors/{vendor_id}")
def get_vendor(vendor_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    v = db.get(Vendor, vendor_id)
    if v is None:
        raise HTTPException(404, "Vendor not found.")
    own_project(db, user, v.project_id)
    return vendor_out(db, v, with_checks=True)


@router.get("/vendors/{vendor_id}/checks")
def vendor_checks(vendor_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    return get_vendor(vendor_id, user, db)["checks"]


@router.post("/vendors/{vendor_id}/assess")
def assess_vendor(vendor_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    v = db.get(Vendor, vendor_id)
    if v is None:
        raise HTTPException(404, "Vendor not found.")
    proj = own_project(db, user, v.project_id)
    bid = db.scalar(select(Bid).where(Bid.vendor_name == v.name, Bid.status == "open").order_by(Bid.version.desc()).limit(1))
    pkg = db.get(Package, bid.package_id) if bid else None
    if not workflow.allowed(db, "A2", automatic=False):
        raise HTTPException(409, "Vendor Trust is paused by the administrator.")
    workflow.run_a2_for_package(db, proj, pkg, [bid], trigger="user") if bid else None
    db.commit()
    return vendor_out(db, db.get(Vendor, vendor_id), with_checks=True)


# ------------------------------------------------------------------ leveling (A3)
@router.get("/packages/{package_id}/leveling")
def get_leveling(package_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    proj, pkg = own_package(db, user, package_id)
    r = workflow.latest_run(db, proj.id, "A3", f"package:{pkg.code}")
    if r is None:
        raise HTTPException(404, "No comparison yet. It runs when bids close.")
    return r.envelope


@router.post("/packages/{package_id}/leveling/run")
def run_leveling(package_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    proj, pkg = own_package(db, user, package_id)
    if pkg.unsealed_at is None:
        raise HTTPException(409, "Bids are still sealed. They open at the deadline, or use Open early.")       # AC-06.1
    if not workflow.allowed(db, "A3", automatic=False):
        raise HTTPException(409, "Bid Leveling is paused by the administrator.")
    run = workflow.run_a3(db, proj, pkg, trigger="user")
    if run is None:
        raise HTTPException(422, "At least two opened bids are needed to compare.")
    db.commit()
    return run.envelope


# ------------------------------------------------------------------ clarifications
@router.get("/packages/{package_id}/clarifications")
def list_clar(package_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    _, pkg = own_package(db, user, package_id)
    out = []
    for c in db.scalars(select(Clarification).where(Clarification.package_id == pkg.id)):
        inv = db.get(Invite, c.invite_id) if c.invite_id else None
        out.append({"id": c.id, "vendor": inv.vendor_name if inv else None, "question": c.question, "answer": c.answer,
                    "shared_with_all": c.shared_with_all, "created_at": c.created_at})
    return out


class ClarPatch(BaseModel):
    answer: str
    shared_with_all: bool = False


@router.patch("/clarifications/{cid}")
def answer_clar(cid: str, body: ClarPatch, user: User = Depends(current_user), db: Session = Depends(get_session)):
    c = db.get(Clarification, cid)
    if c is None:
        raise HTTPException(404, "Clarification not found.")
    _, pkg = own_package(db, user, c.package_id)
    c.answer, c.shared_with_all = body.answer, body.shared_with_all
    recipients = (db.scalars(select(Invite).where(Invite.package_id == pkg.id)) if body.shared_with_all
                  else [db.get(Invite, c.invite_id)] if c.invite_id else [])
    for inv in recipients:
        notify.send_email(inv.email, *runtime_config.render_template(db, "clarification_v1", {"rfq_ref": pkg.rfq_ref, "question": c.question,
                                                                                              "answer": c.answer}))
    db.commit()
    return {"id": c.id, "answer": c.answer, "shared_with_all": c.shared_with_all}


class ClarIn(BaseModel):
    question: str = Field(min_length=3, max_length=4000)
    answer: str | None = Field(default=None, max_length=8000)
    vendor: str | None = None                  # ask on behalf of one invited vendor (e.g. a phone call); None = buyer note
    shared_with_all: bool = False


@router.post("/packages/{package_id}/clarifications", status_code=201)
def create_clar(package_id: str, body: ClarIn, user: User = Depends(current_user), db: Session = Depends(get_session)):
    """Buyer records a clarification (from a call or meeting) or publishes a Q&A addendum; answered + shared → every vendor is told."""
    _, pkg = own_package(db, user, package_id)
    inv = None
    if body.vendor:
        inv = db.scalar(select(Invite).where(Invite.package_id == pkg.id, Invite.vendor_name == body.vendor))
        if inv is None:
            raise HTTPException(422, f"'{body.vendor}' is not invited to this package.")
    c = Clarification(package_id=pkg.id, invite_id=inv.id if inv else None, question=body.question.strip(),
                      answer=(body.answer or "").strip() or None, shared_with_all=body.shared_with_all)
    db.add(c)
    if c.answer:
        recipients = list(db.scalars(select(Invite).where(Invite.package_id == pkg.id))) if body.shared_with_all else [inv] if inv else []
        for r in recipients:
            notify.send_email(r.email, *runtime_config.render_template(db, "clarification_v1", {"rfq_ref": pkg.rfq_ref, "question": c.question,
                                                                                                  "answer": c.answer}))
    db.commit()
    return {"id": c.id, "vendor": body.vendor, "question": c.question, "answer": c.answer, "shared_with_all": c.shared_with_all,
            "created_at": c.created_at}


# ------------------------------------------------------------------ decisions
@router.get("/decisions/pending")
def pending(project_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    p = own_project(db, user, project_id)
    return [{"id": d.id, "type": d.decision_type, "subject": d.subject, "created_at": d.created_at}
            for d in db.scalars(select(Decision).where(Decision.project_id == p.id, Decision.status == "pending"))]


class DecisionIn(BaseModel):
    decision_id: str
    chosen: str
    reason: str | None = None


@router.post("/decisions")
def decide(body: DecisionIn, user: User = Depends(current_user), db: Session = Depends(get_session)):
    d = db.get(Decision, body.decision_id)
    if d is None or d.status != "pending":
        raise HTTPException(404, "No pending decision with that id.")
    proj = own_project(db, user, d.project_id)
    if d.decision_type == "award":
        pkg = db.scalar(select(Package).where(Package.project_id == proj.id, Package.code == d.subject["package_code"]))
        v = db.scalar(select(Vendor).where(Vendor.project_id == proj.id, Vendor.name == body.chosen))
        if v is not None and v.label == "HIGH_RISK" and not (body.reason and body.reason.strip()):
            raise HTTPException(422, "This vendor is high risk. Type a reason to award anyway; it will be stored.")   # BR-11
        if body.chosen != d.subject.get("recommended") and not (body.reason and body.reason.strip()):
            raise HTTPException(422, "Please give a reason for choosing another vendor.")
        from app.conductor import graphs
        # the package graph is paused at await_award (interrupt); resuming it runs BR-12 fresh checks, the award
        # and the item flows. With no waiting thread (graphs off, or the comparison was re-run by hand) confirm directly.
        if not graphs.resume_award(db, proj, pkg, body.chosen, body.reason, user):
            workflow.ensure_fresh_vendor_checks(db, proj, pkg, body.chosen)                                            # BR-12
            workflow.on_award_confirmed(db, proj, pkg, body.chosen, body.reason, user)                                 # AWARD_CONFIRMED
    elif d.decision_type == "accept_deviation":
        from app.models import Item, PassportEvent
        it = db.get(Item, (d.subject or {}).get("item_id"))
        accept = body.chosen in ("accept", "yes")
        if accept and not (body.reason and body.reason.strip()):
            raise HTTPException(422, "Please give a reason for accepting this deviation.")
        if it is not None and it.project_id == proj.id:
            db.add(PassportEvent(project_id=proj.id, item_id=it.id, agent="US", confidence=1.0, status="ok",
                                 event_type="deviation_accepted" if accept else "deviation_rejected",
                                 run_id=(d.subject or {}).get("run_id"),
                                 summary=f"{(d.subject or {}).get('req_code') or 'Deviation'} "
                                         f"{'accepted' if accept else 'rejected'} by {user.name}" + (f": {body.reason}" if body.reason else "")))
    elif d.decision_type == "confirm_match":
        from app.models import Item
        from app.persist import record_alias
        it = db.get(Item, (d.subject or {}).get("item_id"))
        if it is not None and it.project_id == proj.id and body.chosen in ("yes", "confirm") and (d.subject or {}).get("alias"):
            record_alias(db, it, d.subject["alias"], d.subject.get("source") or "bid", d.subject.get("source_ref"),
                         d.subject.get("confidence"), confirmed=True)
    elif d.decision_type == "open_bids_early":
        pkg = db.scalar(select(Package).where(Package.project_id == proj.id, Package.code == (d.subject or {}).get("package_code")))
        if pkg is not None and body.chosen in ("yes", "open") and pkg.status in ("open", "closed"):
            d.status = "done"                                   # the comparison creates the award card in the same request
            workflow.on_bid_deadline_passed(db, proj, pkg, actor=user.email)
    elif d.decision_type == "email_match":
        from app.models import EmailMessage
        em = db.get(EmailMessage, d.subject["email_message_id"])
        if em:
            em.status, em.package_code = ("matched", body.chosen) if body.chosen not in ("not_a_bid",) else ("correspondence", None)
    d.status, d.chosen, d.reason, d.decided_by, d.decided_at = "done", body.chosen, body.reason, user.email, now()
    db.commit()
    return {"id": d.id, "status": d.status, "chosen": d.chosen}
