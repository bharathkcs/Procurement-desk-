"""Response schemas for every LLM call that feeds data (spec 11.3).

Rules: optional fields are explicit `None` ("use null when not stated; never estimate"); enums are closed
lists; numbers are typed and units are separate strings; every extracted value carries the source id and
the exact quote it came from so the trust layer can verify it (12.1, 12.2)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

ClauseType = Literal["INCLUSION", "EXCLUSION", "CONDITION", "NEUTRAL"]
Operator = Literal["min", "max", "equals", "range", "one_of_or_better", "equals_or_approved_equal", "presence", "boolean"]
EventCategory = Literal["chokepoint_closure", "armed_attack_shipping", "port_closure", "cyclone_landfall", "factory_fire",
                        "partial_disruption", "strike_announced", "weather_warning", "congestion", "customs_change",
                        "minor_delay", "irrelevant"]
EventStatus = Literal["confirmed", "reported", "speculative", "resolved"]


class Quoted(BaseModel):
    """A value with the exact text it was read from."""
    value: str | None = None
    quote: str | None = None
    source_id: str | None = None


# ---------------------------------------------------------------- A3 bid leveling
class ScopeLine(BaseModel):
    code: str
    description: str
    spec_ref: str | None = None
    page: int | None = None


class ScopeLines(BaseModel):
    lines: list[ScopeLine] = Field(default_factory=list)


class PriceLine(BaseModel):
    description: str
    qty: float | None = None
    uom: str | None = None
    unit_price: float | None = None
    amount: float | None = None
    source_id: str
    quote: str


class Clause(BaseModel):
    quote: str
    clause_type: ClauseType
    category: str | None = None          # freight | testing | taxes | validity | warranty | escalation | delivery | payment | other
    amount: float | None = None          # INR; null when not written - never estimated
    source_id: str


class CommercialTerms(BaseModel):
    validity_days: int | None = None
    delivery_weeks: float | None = None
    warranty_months: float | None = None
    payment_terms: str | None = None
    price_basis: str | None = None       # ex-works | FOR site | CIF ...
    taxes: str | None = None             # "extra" | "included" | text
    quotes: dict[str, str] = Field(default_factory=dict, description="field name -> exact quote")
    source_ids: dict[str, str] = Field(default_factory=dict, description="field name -> source id")


class BidExtraction(BaseModel):
    vendor_name: str | None = None
    quoted_total: float | None = None
    total_quote: str | None = None
    total_source_id: str | None = None
    price_lines: list[PriceLine] = Field(default_factory=list)
    clauses: list[Clause] = Field(default_factory=list)
    terms: CommercialTerms = Field(default_factory=CommercialTerms)


class ClauseClassification(BaseModel):
    clause_type: ClauseType
    category: str | None = None


class Narrative(BaseModel):
    text: str


class EmailDraft(BaseModel):
    subject: str
    body: str


# ---------------------------------------------------------------- A4 submittal / A8 datasheets
class Requirement(BaseModel):
    req_code: str
    text: str
    parameter: str
    operator: Operator
    value: str | None = None
    unit: str | None = None
    mandatory: bool = True
    source_id: str
    quote: str


class Requirements(BaseModel):
    requirements: list[Requirement] = Field(default_factory=list)


class FoundValue(BaseModel):
    found: bool
    value: str | None = None
    unit: str | None = None
    quote: str | None = None
    source_id: str | None = None


# ---------------------------------------------------------------- A2 vendor identity
class VendorIdentity(BaseModel):
    legal_name: Quoted = Field(default_factory=Quoted)
    tax_id: Quoted = Field(default_factory=Quoted)
    company_reg_no: Quoted = Field(default_factory=Quoted)
    address: Quoted = Field(default_factory=Quoted)
    bank_account_holder: Quoted = Field(default_factory=Quoted)
    website: Quoted = Field(default_factory=Quoted)
    email: Quoted = Field(default_factory=Quoted)


# ---------------------------------------------------------------- A1 email routing
class EmailClassification(BaseModel):
    is_bid: bool
    package_ref: str | None = None
    vendor_name: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_quote: str | None = None


# ---------------------------------------------------------------- A6 events
class EventClassification(BaseModel):
    is_relevant: bool
    location_code: str | None = None
    category: EventCategory
    severity: int = Field(ge=1, le=10)
    status: EventStatus
    expected_delay_days_low: int | None = None
    expected_delay_days_high: int | None = None
    evidence_quote: str | None = None


# ---------------------------------------------------------------- Ask why (section 10)
class QueryRewrite(BaseModel):
    queries: list[str] = Field(default_factory=list, max_length=3)
    vendor: str | None = None
    item: str | None = None
    page: int | None = None


class AskClaim(BaseModel):
    text: str
    source_ids: list[str] = Field(default_factory=list)
    quote: str


class AskAnswer(BaseModel):
    answer: str
    claims: list[AskClaim] = Field(default_factory=list)
    abstain: bool = False
    abstain_reason: str | None = None
    follow_ups: list[str] = Field(default_factory=list)


class JudgeVerdict(BaseModel):
    verdict: Literal["yes", "no", "partial"]
    reason: str | None = None

    @field_validator("verdict", mode="before")
    @classmethod
    def _lower(cls, v):
        return v.lower().strip() if isinstance(v, str) else v


class Summary(BaseModel):
    text: str


class PageText(BaseModel):
    """Vision fallback: text of a scanned page or image table, row by row."""
    lines: list[str] = Field(default_factory=list)


class DatasheetParameter(BaseModel):
    parameter: str
    value: str | None = None
    unit: str | None = None
    quote: str
    source_id: str


class DatasheetParameters(BaseModel):
    """A8: properties of one datasheet product, each with its exact quote."""
    product_name: Quoted = Field(default_factory=Quoted)
    manufacturer: Quoted = Field(default_factory=Quoted)
    parameters: list[DatasheetParameter] = Field(default_factory=list)


SCHEMAS: dict[str, type[BaseModel]] = {c.__name__: c for c in (
    ScopeLines, BidExtraction, ClauseClassification, Narrative, EmailDraft, Requirements, FoundValue, VendorIdentity,
    EmailClassification, EventClassification, QueryRewrite, AskAnswer, JudgeVerdict, Summary, PageText, DatasheetParameters)}
