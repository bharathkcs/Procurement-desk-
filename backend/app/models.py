"""SQLAlchemy 2.0 models for the Phase 0 slice (spec section 7.1, 7.2, 7.4, 7.6).

Primary keys are uuid4 hex strings for now (spec calls for UUIDv7; swap the
`new_id` factory). `passport_events` is append-only by convention: nothing in
the app updates or deletes rows.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


def new_id() -> str:
    return uuid.uuid4().hex


def now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(80))
    email: Mapped[str] = mapped_column(String(254), unique=True)          # lower-cased (BR-01)
    theme: Mapped[str] = mapped_column(String(10), default="system")
    language: Mapped[str] = mapped_column(String(5), default="en")
    phone: Mapped[str | None] = mapped_column(String(30))
    notify_channels: Mapped[list | None] = mapped_column(JSON, default=lambda: ["dashboard", "email"])
    status: Mapped[str] = mapped_column(String(10), default="active")           # active | blocked | deleted
    blocked_reason: Mapped[str | None] = mapped_column(Text)
    session_epoch: Mapped[int] = mapped_column(Integer, default=0)              # bump = force sign-out
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SecretRow(Base):
    __tablename__ = "secrets"
    name: Mapped[str] = mapped_column(String(80), primary_key=True)
    ciphertext: Mapped[str] = mapped_column(Text)
    last4: Mapped[str] = mapped_column(String(4))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AdminAccess(Base):
    __tablename__ = "admin_access_log"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    path_redacted: Mapped[str] = mapped_column(String(200))
    outcome: Mapped[str] = mapped_column(String(20))           # ok | bad_token | blocked_ip | allowlist_denied
    ip_trunc: Mapped[str | None] = mapped_column(String(60))
    os: Mapped[str | None] = mapped_column(String(40))
    browser: Mapped[str | None] = mapped_column(String(40))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    site_city: Mapped[str | None] = mapped_column(String(100))
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    timezone: Mapped[str] = mapped_column(String(50), default="Asia/Kolkata")
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Package(Base):
    __tablename__ = "packages"
    __table_args__ = (UniqueConstraint("project_id", "code"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    code: Mapped[str] = mapped_column(String(40))
    rfq_ref: Mapped[str] = mapped_column(String(60))                      # BR-02: RFQ-<CODE>
    title: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(60), default="switchgear")
    status: Mapped[str] = mapped_column(String(20), default="draft")   # draft|open|closed|awaiting_award|awarded
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    grace_hours: Mapped[int] = mapped_column(Integer, default=0)
    unsealed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opened_early_by: Mapped[str | None] = mapped_column(String(120))
    awarded_vendor: Mapped[str | None] = mapped_column(String(200))
    award_reason: Mapped[str | None] = mapped_column(Text)
    awarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (UniqueConstraint("project_id", "code"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    package_id: Mapped[str | None] = mapped_column(ForeignKey("packages.id"))
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200))
    required_on_site: Mapped[date | None] = mapped_column(Date)           # None => "date needed" (BR-51)
    total_float_days: Mapped[int | None] = mapped_column(Integer)
    origin_country: Mapped[str | None] = mapped_column(String(80))
    origin_city: Mapped[str | None] = mapped_column(String(80))
    ship_mode: Mapped[str | None] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="open")
    vendor_name: Mapped[str | None] = mapped_column(String(200))
    category: Mapped[str | None] = mapped_column(String(80))           # lead-time category, e.g. "MV switchgear"
    rating_class: Mapped[str | None] = mapped_column(String(40))
    manufacturer_region: Mapped[str | None] = mapped_column(String(40))
    quoted_lead_time_weeks: Mapped[float | None] = mapped_column(Float)
    po_date: Mapped[date | None] = mapped_column(Date)
    submittal_state: Mapped[str] = mapped_column(String(20), default="not_submitted")
    release_date: Mapped[date | None] = mapped_column(Date)
    route: Mapped[list | None] = mapped_column(JSON)
    lane_code: Mapped[str | None] = mapped_column(String(40))
    is_import: Mapped[bool] = mapped_column(Boolean, default=False)


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("project_id", "sha256"),)          # de-duplication
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    package_id: Mapped[str | None] = mapped_column(ForeignKey("packages.id"))
    item_id: Mapped[str | None] = mapped_column(ForeignKey("items.id"))
    kind: Mapped[str] = mapped_column(String(20))        # spec | bid | submittal | schedule | procurement_log | other
    filename: Mapped[str] = mapped_column(String(255))
    mime: Mapped[str] = mapped_column(String(80))
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(300))
    pages: Mapped[int | None] = mapped_column(Integer)
    vendor_name: Mapped[str | None] = mapped_column(String(200))
    meta: Mapped[dict | None] = mapped_column(JSON)
    suspicious_content: Mapped[list | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AgentRun(Base):
    __tablename__ = "agent_runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str | None] = mapped_column(String(32))
    subject_key: Mapped[str | None] = mapped_column(String(200))       # package:SWG-01 | item:SWG-01 | vendor:<name> | watch
    agent: Mapped[str] = mapped_column(String(40))
    trigger: Mapped[str] = mapped_column(String(10), default="user")
    trigger_ref: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20))
    input_hash: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str | None] = mapped_column(String(120), unique=True)
    envelope: Mapped[dict | None] = mapped_column(JSON)
    models: Mapped[list | None] = mapped_column(JSON)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    steps: Mapped[list | None] = mapped_column(JSON)                    # node step log (spec 8.3)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PassportEvent(Base):
    __tablename__ = "passport_events"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    item_id: Mapped[str | None] = mapped_column(ForeignKey("items.id"))
    package_id: Mapped[str | None] = mapped_column(ForeignKey("packages.id"))
    agent: Mapped[str] = mapped_column(String(10))
    event_type: Mapped[str] = mapped_column(String(40))
    summary: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(20))
    run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Vendor(Base):
    __tablename__ = "vendors"
    __table_args__ = (UniqueConstraint("project_id", "name"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(254))
    gstin: Mapped[str | None] = mapped_column(String(20))
    label: Mapped[str | None] = mapped_column(String(20))
    ml_risk_score: Mapped[float | None] = mapped_column(Float)
    assessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_id: Mapped[str | None] = mapped_column(String(32))


class VendorCheck(Base):
    __tablename__ = "vendor_checks"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.id"))
    check_type: Mapped[str] = mapped_column(String(40))
    result: Mapped[str] = mapped_column(String(20))
    value: Mapped[dict | None] = mapped_column(JSON)
    evidence_text: Mapped[str | None] = mapped_column(Text)
    source_name: Mapped[str | None] = mapped_column(String(200))
    source_url: Mapped[str | None] = mapped_column(String(500))
    checked_at: Mapped[str | None] = mapped_column(String(40))
    provider: Mapped[str] = mapped_column(String(10), default="mock")


class Invite(Base):
    __tablename__ = "invites"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    package_id: Mapped[str] = mapped_column(ForeignKey("packages.id"))
    vendor_name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(254))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)      # AC-03.1: only the hash is stored
    status: Mapped[str] = mapped_column(String(20), default="created")     # created|invited|opened|submitted|updated|declined
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Bid(Base):
    __tablename__ = "bids"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    package_id: Mapped[str] = mapped_column(ForeignKey("packages.id"))
    invite_id: Mapped[str | None] = mapped_column(ForeignKey("invites.id"))
    vendor_name: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(10))                        # portal|email|upload
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(10), default="sealed")      # sealed|open
    receipt_no: Mapped[str] = mapped_column(String(60))
    form: Mapped[dict | None] = mapped_column(JSON)
    document_ids: Mapped[list | None] = mapped_column(JSON)
    late: Mapped[bool] = mapped_column(Boolean, default=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Clarification(Base):
    __tablename__ = "clarifications"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    package_id: Mapped[str] = mapped_column(ForeignKey("packages.id"))
    invite_id: Mapped[str | None] = mapped_column(ForeignKey("invites.id"))
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str | None] = mapped_column(Text)
    shared_with_all: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class EmailMessage(Base):
    __tablename__ = "email_messages"
    __table_args__ = (UniqueConstraint("provider", "provider_message_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    provider: Mapped[str] = mapped_column(String(20))
    provider_message_id: Mapped[str] = mapped_column(String(200))
    sender: Mapped[str] = mapped_column(String(254))
    subject: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20))                        # matched|needs_user|correspondence
    package_code: Mapped[str | None] = mapped_column(String(40))
    match_method: Mapped[str | None] = mapped_column(String(30))
    confidence: Mapped[float | None] = mapped_column(Float)
    evidence: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Integration(Base):
    __tablename__ = "integrations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    provider: Mapped[str] = mapped_column(String(20))
    config: Mapped[dict | None] = mapped_column(JSON)                      # secrets are referenced, never returned
    cursor: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="connected")


class WatchEventRow(Base):
    __tablename__ = "watch_events"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    group_id: Mapped[str] = mapped_column(String(120), unique=True)
    location: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(40))
    severity_final: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))
    data: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    group_id: Mapped[str] = mapped_column(String(120))
    severity: Mapped[int] = mapped_column(Integer)
    message: Mapped[str] = mapped_column(Text)
    channels: Mapped[list] = mapped_column(JSON)
    affected_items: Mapped[list] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="open")        # open|handled|snoozed|resolved
    snooze_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Decision(Base):
    __tablename__ = "decisions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    decision_type: Mapped[str] = mapped_column(String(30))                 # award|email_match|open_early|deviation
    subject: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="pending")     # pending|done
    chosen: Mapped[str | None] = mapped_column(String(200))
    reason: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AskMessage(Base):
    __tablename__ = "ask_messages"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    session_id: Mapped[str] = mapped_column(String(32))
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str | None] = mapped_column(String(20))              # answered | abstained | partially_verified
    confidence: Mapped[float | None] = mapped_column(Float)
    llm_call_ids: Mapped[list | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ConfigEntry(Base):
    __tablename__ = "config_entries"
    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
    updated_by: Mapped[str | None] = mapped_column(String(120))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    actor: Mapped[str] = mapped_column(String(120))
    action: Mapped[str] = mapped_column(String(60))
    target: Mapped[str] = mapped_column(String(200))
    before: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
    after: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
    reverted_by: Mapped[str | None] = mapped_column(String(32))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class UsageEvent(Base):
    __tablename__ = "usage_events"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(32))
    path: Mapped[str] = mapped_column(String(200))
    method: Mapped[str] = mapped_column(String(8))
    status: Mapped[int] = mapped_column(Integer)
    actor_type: Mapped[str] = mapped_column(String(10), default="user")      # user | vendor | admin
    name: Mapped[str] = mapped_column(String(40), default="request")          # page_view, ask_why, decision, ... or request
    country: Mapped[str | None] = mapped_column(String(60))
    city: Mapped[str | None] = mapped_column(String(80))
    ip_trunc: Mapped[str | None] = mapped_column(String(60))
    os: Mapped[str | None] = mapped_column(String(40))
    device: Mapped[str | None] = mapped_column(String(20))
    browser: Mapped[str | None] = mapped_column(String(30))
    latency_ms: Mapped[int] = mapped_column(Integer)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class OutboxEvent(Base):
    """Transactional outbox (spec 8.4): written in the same transaction as the data change, then dispatched."""
    __tablename__ = "outbox_events"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    event: Mapped[str] = mapped_column(String(40))
    project_id: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(12), default="pending")     # pending | processing | done | failed | skipped
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ContentString(Base):
    __tablename__ = "content_strings"
    __table_args__ = (UniqueConstraint("key", "language"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    key: Mapped[str] = mapped_column(String(300))
    language: Mapped[str] = mapped_column(String(5))
    text: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[str | None] = mapped_column(String(120))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Announcement(Base):
    __tablename__ = "announcements"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    text: Mapped[str] = mapped_column(Text)
    tone: Mapped[str] = mapped_column(String(10), default="info")              # info | warning | critical
    project_id: Mapped[str | None] = mapped_column(String(32))                 # null = everyone
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


# =====================================================================================================
# Spec section 7 / 22.6 tables added in revision 2 (additive). Agents keep returning the 8.1 envelope
# (stored in agent_runs.envelope); app/persist.py also writes each output into the normalised tables
# below so they can be queried, indexed for Ask why and audited row by row.
# =====================================================================================================
EMBEDDING_DIM = 1024


class Embedding(TypeDecorator):
    """vector(1024) with pgvector on PostgreSQL; a JSON list elsewhere (SQLite dev/test)."""
    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            try:
                from pgvector.sqlalchemy import Vector
                return dialect.type_descriptor(Vector(EMBEDDING_DIM))
            except ImportError:                                       # pragma: no cover
                pass
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return [float(x) for x in value]

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return [float(x) for x in value]


# ---------------------------------------------------------------- 7.1 identity and projects
class ProjectMember(Base):
    __tablename__ = "project_members"
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(20), default="owner")               # owner only in the first release


class SettingRow(Base):
    __tablename__ = "settings"
    __table_args__ = (UniqueConstraint("scope", "scope_id", "key"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    scope: Mapped[str] = mapped_column(String(10))                               # global | project | user
    scope_id: Mapped[str | None] = mapped_column(String(32))
    key: Mapped[str] = mapped_column(String(120))
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


# ---------------------------------------------------------------- 7.2 passport
class ItemAlias(Base):
    __tablename__ = "item_aliases"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"))
    alias: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(20))                              # spec | bid | po | schedule
    source_ref: Mapped[str | None] = mapped_column(String(200))
    match_confidence: Mapped[float | None] = mapped_column(Float)
    confirmed_by_user: Mapped[bool] = mapped_column(Boolean, default=False)


# ---------------------------------------------------------------- 7.3 vendors
class VendorContact(Base):
    __tablename__ = "vendor_contacts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.id"))
    name: Mapped[str | None] = mapped_column(String(120))
    email: Mapped[str | None] = mapped_column(String(254))
    phone: Mapped[str | None] = mapped_column(String(30))


# ---------------------------------------------------------------- 7.4 documents and retrieval
class ChunkRow(Base):
    __tablename__ = "chunks"
    __table_args__ = (Index("ix_chunks_doc_page", "document_id", "page"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    document_id: Mapped[str | None] = mapped_column(ForeignKey("documents.id"))   # null for decision-record chunks
    run_id: Mapped[str | None] = mapped_column(String(32))                       # record chunks: the agent run
    kind: Mapped[str] = mapped_column(String(10), default="document")            # document | record
    page: Mapped[int | None] = mapped_column(Integer)
    line_start: Mapped[int | None] = mapped_column(Integer)
    line_end: Mapped[int | None] = mapped_column(Integer)
    bbox: Mapped[list | None] = mapped_column(JSON)
    section_path: Mapped[str | None] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    text_hash: Mapped[str] = mapped_column(String(64))                           # embedding cache key
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    meta: Mapped[dict | None] = mapped_column(JSON)                              # package/item/vendor/kind/agent filters
    embedding: Mapped[list | None] = mapped_column(Embedding)
    embedding_model: Mapped[str | None] = mapped_column(String(80))


class Extraction(Base):
    __tablename__ = "extractions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    document_id: Mapped[str | None] = mapped_column(ForeignKey("documents.id"))
    agent: Mapped[str] = mapped_column(String(10))
    schema_name: Mapped[str] = mapped_column(String(60))
    schema_version: Mapped[str] = mapped_column(String(10), default="1.0")
    data: Mapped[dict] = mapped_column(JSON)
    confidence: Mapped[float | None] = mapped_column(Float)
    model: Mapped[str | None] = mapped_column(String(120))                       # "rules" when no LLM was used
    prompt_version: Mapped[str | None] = mapped_column(String(20))
    run_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


# ---------------------------------------------------------------- 7.5 agent outputs
class VendorAssessment(Base):
    __tablename__ = "vendor_assessments"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.id"))
    package_id: Mapped[str | None] = mapped_column(ForeignKey("packages.id"))
    label: Mapped[str] = mapped_column(String(20))                               # VERIFIED | HIGH_RISK | UNVERIFIED
    rule_reasons: Mapped[list | None] = mapped_column(JSON)
    ml_score: Mapped[float | None] = mapped_column(Float)
    checks_completed_pct: Mapped[float | None] = mapped_column(Float)
    next_steps: Mapped[list | None] = mapped_column(JSON)
    run_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LevelingRun(Base):
    __tablename__ = "leveling_runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    package_id: Mapped[str] = mapped_column(ForeignKey("packages.id"))
    status: Mapped[str] = mapped_column(String(20))
    recommended_vendor: Mapped[str | None] = mapped_column(String(200))
    recommendation: Mapped[dict | None] = mapped_column(JSON)
    confidence: Mapped[float | None] = mapped_column(Float)
    run_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LevelingLine(Base):
    __tablename__ = "leveling_lines"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    leveling_run_id: Mapped[str] = mapped_column(ForeignKey("leveling_runs.id"))
    vendor: Mapped[str] = mapped_column(String(200))
    scope_item: Mapped[str] = mapped_column(String(200))
    treatment: Mapped[str] = mapped_column(String(20))      # included|excluded|priced_separately|not_mentioned|condition
    quoted_amount: Mapped[float | None] = mapped_column(Numeric(18, 2))
    adder_amount: Mapped[float | None] = mapped_column(Numeric(18, 2))
    adder_basis: Mapped[str | None] = mapped_column(String(20))                  # vendor_stated | peer_median | unpriced
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    anomaly_flag: Mapped[str | None] = mapped_column(String(40))
    sources: Mapped[list | None] = mapped_column(JSON)


class SubmittalReview(Base):
    __tablename__ = "submittal_reviews"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    item_id: Mapped[str | None] = mapped_column(ForeignKey("items.id"))
    document_id: Mapped[str | None] = mapped_column(ForeignKey("documents.id"))
    spec_document_id: Mapped[str | None] = mapped_column(ForeignKey("documents.id"))
    overall: Mapped[str] = mapped_column(String(30))
    counts: Mapped[dict | None] = mapped_column(JSON)
    est_resubmittal_days: Mapped[int | None] = mapped_column(Integer)
    run_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RequirementCheck(Base):
    __tablename__ = "requirement_checks"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    review_id: Mapped[str] = mapped_column(ForeignKey("submittal_reviews.id"))
    req_code: Mapped[str] = mapped_column(String(20))
    parameter: Mapped[str] = mapped_column(String(200))
    operator: Mapped[str | None] = mapped_column(String(30))
    spec_value: Mapped[str | None] = mapped_column(String(200))
    spec_unit: Mapped[str | None] = mapped_column(String(30))
    submittal_value: Mapped[str | None] = mapped_column(String(200))
    submittal_unit: Mapped[str | None] = mapped_column(String(30))
    verdict: Mapped[str] = mapped_column(String(20))                             # COMPLIES|DEVIATES|MISSING|NEEDS_REVIEW
    rule_applied: Mapped[str | None] = mapped_column(Text)
    spec_source: Mapped[dict | None] = mapped_column(JSON)
    submittal_source: Mapped[dict | None] = mapped_column(JSON)


class LeadTimePrediction(Base):
    __tablename__ = "lead_time_predictions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"))
    p10_weeks: Mapped[float | None] = mapped_column(Float)
    p50_weeks: Mapped[float | None] = mapped_column(Float)
    p90_weeks: Mapped[float | None] = mapped_column(Float)
    p10_date: Mapped[date | None] = mapped_column(Date)
    p50_date: Mapped[date | None] = mapped_column(Date)
    p90_date: Mapped[date | None] = mapped_column(Date)
    method: Mapped[str | None] = mapped_column(String(20))                       # ml | benchmark_prior | quote_only
    model_version: Mapped[str | None] = mapped_column(String(40))
    drivers: Mapped[list | None] = mapped_column(JSON)
    n_comparables: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))
    run_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RouteRow(Base):
    __tablename__ = "routes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"), unique=True)
    legs: Mapped[list] = mapped_column(JSON)                  # [{from, to, mode, points: [geo_point_codes]}]


class GeoPoint(Base):
    __tablename__ = "geo_points"
    code: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(20))                                # port | chokepoint | city | plant
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    aliases: Mapped[list | None] = mapped_column(JSON)


class RiskRun(Base):
    __tablename__ = "risk_runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"))
    p_late: Mapped[float | None] = mapped_column(Float)
    expected_delay_days: Mapped[float | None] = mapped_column(Float)
    arrival_p10: Mapped[date | None] = mapped_column(Date)
    arrival_p50: Mapped[date | None] = mapped_column(Date)
    arrival_p90: Mapped[date | None] = mapped_column(Date)
    n_sims: Mapped[int | None] = mapped_column(Integer)
    seed: Mapped[int | None] = mapped_column(Integer)
    inputs: Mapped[dict | None] = mapped_column(JSON)
    drivers: Mapped[list | None] = mapped_column(JSON)
    actions: Mapped[list | None] = mapped_column(JSON)
    rank: Mapped[float | None] = mapped_column(Float)
    run_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AlternativeRow(Base):
    __tablename__ = "alternatives"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"))
    product_name: Mapped[str] = mapped_column(String(200))
    manufacturer: Mapped[str | None] = mapped_column(String(200))
    datasheet_document_id: Mapped[str | None] = mapped_column(ForeignKey("documents.id"))
    requirements_met: Mapped[int] = mapped_column(Integer)
    requirements_total: Mapped[int] = mapped_column(Integer)
    gaps: Mapped[list | None] = mapped_column(JSON)
    sources: Mapped[list | None] = mapped_column(JSON)
    run_id: Mapped[str | None] = mapped_column(String(32))


# ---------------------------------------------------------------- 7.6 runs, Ask why, learning, ML
class LlmCall(Base):
    """Append-only (12.7)."""
    __tablename__ = "llm_calls"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    run_id: Mapped[str | None] = mapped_column(String(32))
    purpose: Mapped[str] = mapped_column(String(80))                             # prompt name, e.g. a3.extract_clauses
    role: Mapped[str] = mapped_column(String(12))                                # REASONING | EXTRACTION | FAST | VISION | JUDGE
    model: Mapped[str] = mapped_column(String(120))
    prompt_version: Mapped[str | None] = mapped_column(String(20))
    temperature: Mapped[float] = mapped_column(Float, default=0.0)
    top_p: Mapped[float] = mapped_column(Float, default=1.0)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    request_hash: Mapped[str] = mapped_column(String(64))
    response_ok: Mapped[bool] = mapped_column(Boolean, default=True)
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AskSession(Base):
    __tablename__ = "ask_sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    scope: Mapped[dict | None] = mapped_column(JSON)                             # agent + object id
    summary: Mapped[str | None] = mapped_column(Text)                            # older turns summarised (10.8)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Correction(Base):
    __tablename__ = "corrections"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    run_id: Mapped[str | None] = mapped_column(String(32))
    object_table: Mapped[str] = mapped_column(String(60))
    object_id: Mapped[str] = mapped_column(String(64))
    field: Mapped[str] = mapped_column(String(80))
    old_value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
    new_value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    comment: Mapped[str | None] = mapped_column(Text)
    used_for_training: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MlModel(Base):
    __tablename__ = "ml_models"
    __table_args__ = (UniqueConstraint("name", "version"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(60))
    version: Mapped[str] = mapped_column(String(20))
    task: Mapped[str | None] = mapped_column(String(120))
    dataset_hash: Mapped[str | None] = mapped_column(String(64))
    metrics: Mapped[dict | None] = mapped_column(JSON)
    gate: Mapped[dict | None] = mapped_column(JSON)
    passed_gate: Mapped[bool] = mapped_column(Boolean, default=False)
    artifact_key: Mapped[str | None] = mapped_column(String(300))
    model_card: Mapped[dict | None] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


# ---------------------------------------------------------------- 22.6 admin console and analytics
class ConfigHistory(Base):
    """Append-only version history of every config_entries change (22.4 step 3)."""
    __tablename__ = "config_history"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    key: Mapped[str] = mapped_column(String(120))
    version: Mapped[int] = mapped_column(Integer)
    old_value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
    new_value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
    changed_by_name: Mapped[str | None] = mapped_column(String(120))
    ip: Mapped[str | None] = mapped_column(String(60))
    reason: Mapped[str | None] = mapped_column(Text)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ContentTemplate(Base):
    __tablename__ = "content_templates"
    __table_args__ = (UniqueConstraint("name", "version"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    channel: Mapped[str] = mapped_column(String(10))                             # email | sms | whatsapp | voice
    name: Mapped[str] = mapped_column(String(60))
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    variables: Mapped[list | None] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class NavItem(Base):
    __tablename__ = "nav_items"
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    label_key: Mapped[str] = mapped_column(String(80))
    icon: Mapped[str | None] = mapped_column(String(40))
    order: Mapped[int] = mapped_column(Integer, default=0)
    visible: Mapped[bool] = mapped_column(Boolean, default=True)
    required_feature: Mapped[str | None] = mapped_column(String(60))


class AdminSession(Base):
    __tablename__ = "admin_sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    actor_name: Mapped[str | None] = mapped_column(String(120))
    ip_trunc: Mapped[str | None] = mapped_column(String(60))
    city: Mapped[str | None] = mapped_column(String(80))
    country: Mapped[str | None] = mapped_column(String(60))
    os: Mapped[str | None] = mapped_column(String(40))
    browser: Mapped[str | None] = mapped_column(String(40))
    device_type: Mapped[str | None] = mapped_column(String(20))
    read_only: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AnalyticsSession(Base):
    __tablename__ = "analytics_sessions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(32))
    actor_type: Mapped[str] = mapped_column(String(10), default="user")          # user | vendor | admin
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    duration_s: Mapped[int] = mapped_column(Integer, default=0)
    pages: Mapped[int] = mapped_column(Integer, default=0)
    events: Mapped[int] = mapped_column(Integer, default=0)
    entry_path: Mapped[str | None] = mapped_column(String(200))
    exit_path: Mapped[str | None] = mapped_column(String(200))
    country: Mapped[str | None] = mapped_column(String(60))
    region: Mapped[str | None] = mapped_column(String(80))
    city: Mapped[str | None] = mapped_column(String(80))
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)
    tz: Mapped[str | None] = mapped_column(String(50))
    ip_trunc: Mapped[str | None] = mapped_column(String(60))
    os: Mapped[str | None] = mapped_column(String(40))
    os_version: Mapped[str | None] = mapped_column(String(20))
    device_type: Mapped[str | None] = mapped_column(String(20))
    device_brand: Mapped[str | None] = mapped_column(String(40))
    device_model: Mapped[str | None] = mapped_column(String(60))
    browser: Mapped[str | None] = mapped_column(String(40))
    browser_version: Mapped[str | None] = mapped_column(String(20))
    screen: Mapped[str | None] = mapped_column(String(20))
    language: Mapped[str | None] = mapped_column(String(10))
    theme: Mapped[str | None] = mapped_column(String(10))
