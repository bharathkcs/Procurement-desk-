"""A2 Vendor Trust (spec section 9, A2).

identity (bid form + documents, every field with a quote) -> checks through a
RegistryProvider -> checks_completed_pct -> BR-10 label -> ML score (ranking
only, gated) -> next steps with email drafts. A check with no source is
`not_checked`, never `pass` (AC-A2.2). The word for deliberate deception is
never emitted (BR-11 / AC-07.1)."""
from __future__ import annotations

import json
import re
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from rapidfuzz import fuzz

from app.agents.base import BaseAgent, Envelope, RunMeta, SourceBook, band
from app.config import REPO_ROOT
from app.ml.train import load_model  # noqa: F401
from app.parsing.pdf import ParsedDocument
from app.rules.vendor_rules import HARD, OUTPUT_CODE, REASON_TEXT, vendor_label
from app.trust.citations import source_for_line

_GSTIN = re.compile(r"\bGSTIN\s*[:\-]?\s*([0-9A-Z]{15})\b")
_CIN = re.compile(r"\bCIN\s*[:\-]?\s*([LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6})\b")
_EMAIL = re.compile(r"\b[\w.+-]+@([\w-]+\.[\w.-]+)\b")
_FREE_MAIL = {"gmail.com", "yahoo.com", "yahoo.co.in", "hotmail.com", "outlook.com", "rediffmail.com", "proton.me", "protonmail.com", "icloud.com"}
_NAME = re.compile(r"^(?:Quotation|Offer|Proposal|Quote|Bid)\s*[-–:]\s*(.+)$", re.I)

CHECK_TYPES = ["tax_registration", "company_registration", "debarment", "court_cases", "certificates", "bank_name_match",
               "domain_age", "email_domain", "address", "document_forensics", "price_sanity", "references"]


@dataclass
class Check:
    type: str
    result: str                       # pass | fail | not_found | not_checked | error
    value: dict = field(default_factory=dict)
    evidence: str = ""
    source_name: str | None = None
    source_url: str | None = None
    checked_at: str | None = None
    provider: str = "mock"

    def __post_init__(self):
        if self.result in ("pass", "fail") and not self.source_name:      # AC-A2.2
            self.result, self.evidence = "not_checked", "no source available"


class RegistryProvider:
    name = "base"

    def lookup(self, identity: dict) -> dict | None: ...
    def debarment(self) -> dict: ...


class MockRegistryProvider(RegistryProvider):
    """Reads data/mock_registry/vendors.json (demo mode)."""
    name = "mock"

    def __init__(self, path: Path | None = None):
        self.data = json.loads((path or REPO_ROOT / "data/mock_registry/vendors.json").read_text())

    def lookup(self, identity: dict) -> dict | None:
        for v in self.data["vendors"]:
            m = v["match"]
            if identity.get("gstin") and m.get("gstin") == identity["gstin"]:
                return v
            if identity.get("legal_name") and fuzz.token_set_ratio(m["name"].lower(), identity["legal_name"].lower()) >= 95:
                return v
        return None

    def debarment(self) -> dict:
        return self.data["debarment_list"]

    @property
    def snapshot_date(self) -> str:
        return self.data.get("snapshot_date", "")


def extract_identity(docs: list[ParsedDocument], form: dict | None = None) -> tuple[dict, dict, list[str]]:
    """LLM seam (schema VendorIdentity). Returns (identity, {field: (doc, line)}, conflicts)."""
    ident: dict = {}
    where: dict = {}
    conflicts: list[str] = []
    for d in docs:
        for ln in d.clean_lines():
            for key, rx in (("legal_name", _NAME), ("gstin", _GSTIN), ("cin", _CIN)):
                m = rx.search(ln.text)
                if not m:
                    continue
                val = m.group(1).strip()
                if key in ident and ident[key] != val:
                    conflicts.append(f"{key} differs between documents: '{ident[key]}' vs '{val}'")
                    continue
                ident.setdefault(key, val)
                where.setdefault(key, (d, ln))
            m = _EMAIL.search(ln.text)
            if m and "email" not in ident:
                ident["email"], where["email"] = m.group(0), (d, ln)
    for k, v in (form or {}).items():
        if v in (None, ""):
            continue
        if k in ident and str(ident[k]).lower() != str(v).lower():
            conflicts.append(f"{k} on the bid form ('{v}') differs from the documents ('{ident[k]}')")
        ident.setdefault(k, v)
    return ident, where, conflicts


_LLM_KEYS = {"legal_name": "legal_name", "tax_id": "gstin", "company_reg_no": "cin", "address": "address",
             "bank_account_holder": "bank_account_holder", "website": "website", "email": "email"}


def llm_identity(docs: list[ParsedDocument], vendor: str, run_id: str | None = None) -> tuple[dict, dict, list[str], list]:
    """A2 step 1 with the `a2.extract_identity` prompt. Every field must come with a quote that is found on a clean line
    of the cited document and that contains the value; entity fields also pass the no-fabrication guard (12.2).
    Returns (identity, {field: (doc, line)}, warnings, llm_results). Empty when no model is available."""
    from app.llm import router
    from app.trust.fabrication import check_fields
    from app.trust.grounding import locate, page_sources, verified_in
    if not docs or not router.prompt_available("a2.extract_identity"):
        return {}, {}, [], []
    srcs = [s for i, d in enumerate(docs) for s in page_sources(d, prefix=f"D{i}P")]
    res = router.try_complete("a2.extract_identity", {"vendor": vendor}, sources=srcs, run_id=run_id)
    if res is None:
        return {}, {}, [], []
    corpus = "\n".join(s.text for s in srcs)
    ident, where, warns = {}, {}, []
    for f, key in _LLM_KEYS.items():
        q = getattr(res.data, f)
        if not q.value:
            continue
        m = re.match(r"D(\d+)P(\d+)$", q.source_id or "")
        doc = docs[int(m.group(1))] if m and int(m.group(1)) < len(docs) else None
        line = locate(q.quote, doc, int(m.group(2))) if doc is not None else None
        if line is None or not verified_in(q.value, q.quote or ""):
            warns.append(f"Identity field '{f}' from the model could not be verified against the documents; not used.")
            continue
        fab = check_fields({"vendor_name" if f == "legal_name" else f: q.value}, corpus)
        if not fab.ok:
            warns.append(f"Identity field '{f}' blocked by the no-fabrication guard.")
            continue
        val = q.value.strip()
        if key == "gstin" and not re.fullmatch(r"[0-9A-Z]{15}", val):
            key = "tax_id"
        ident[key], where[key] = val, (doc, line)
    return ident, where, warns, [res]


def _llm_draft(vendor: str, step: str, ask_for: str, run_id: str | None) -> dict | None:
    """Next-step email draft (temperature 0.3, the user sends). Never sent automatically (BR-61)."""
    from app.llm import router
    if not router.prompt_available("a2.draft_email"):
        return None
    res = router.try_complete("a2.draft_email", {"vendor": vendor, "step": step, "ask_for": ask_for}, run_id=run_id)
    if res is None or "fraud" in (res.data.subject + res.data.body).lower():           # AC-07.1
        return None
    return {"draft": {"subject": res.data.subject, "body": res.data.body}, "res": res}


def _same(a, b) -> bool:
    return fuzz.token_set_ratio(str(a).lower(), str(b).lower()) >= 95


def pdf_edited_after_signing(meta: dict | None) -> bool | None:
    if not meta:
        return None
    c, m = meta.get("creationDate") or "", meta.get("modDate") or ""
    if not c or not m:
        return None
    return m[:16] > c[:16] if len(m) >= 16 and len(c) >= 16 else None


class VendorTrustAgent(BaseAgent):
    code, name, version = "A2", "vendor_trust", "1.0.0"

    def __init__(self, provider: RegistryProvider | None = None):
        if provider is None:
            from app.agents.a2_vendor_trust.providers import make_provider      # REGISTRY_MODE: mock (default) | live
            provider = make_provider()
        self.provider = provider

    def run(self, vendor_name: str, docs: list[ParsedDocument] | None = None, form: dict | None = None,
            quoted_total: float | None = None, peer_totals: list[float] | None = None,
            pdf_meta: dict | None = None) -> Envelope:
        t0 = time.perf_counter()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        book = SourceBook()
        warnings: list[str] = []
        docs = docs or []
        identity, where, conflicts = extract_identity(docs, {"legal_name": vendor_name, **(form or {})})
        run_id = self.new_run_id()
        llm_ident, llm_where, llm_warn, llm_results = llm_identity(docs, vendor_name, run_id)
        warnings += llm_warn
        for k, v in llm_ident.items():                     # model values fill gaps; disagreements are conflicts (needs you)
            if k not in identity:
                identity[k], where[k] = v, llm_where[k]
            elif not _same(identity[k], v):
                conflicts.append(f"{k} differs between documents: '{identity[k]}' vs '{v}'")
        warnings += conflicts
        id_sources = {k: book.add(source_for_line("", d, ln)) for k, (d, ln) in where.items()}

        reg = self.provider.lookup(identity)
        src = lambda e: {"type": "registry", "description": e.get("source"), "url": e.get("url"), "checked_at": now}  # noqa: E731
        checks: list[Check] = []

        def add(c: Check) -> None:
            checks.append(c)

        # tax registration
        if not identity.get("gstin") and not (reg and reg.get("tax_registration")):
            add(Check("tax_registration", "not_checked", {"status": "not_provided"}, "no GSTIN provided"))
        elif reg and reg.get("tax_registration"):
            e = reg["tax_registration"]
            add(Check("tax_registration", "fail" if e["status"] == "cancelled" else "pass" if e["status"] == "active" else "not_found",
                      {"status": e["status"]}, f"GST status: {e['status']}", e["source"], e.get("url"), now, self.provider.name))
        else:
            add(Check("tax_registration", "not_found", {"status": "not_found"}, "GSTIN not found at provider", "GST verification (mock provider)", None, now))
        # company registration
        if reg and reg.get("company_registration"):
            e = reg["company_registration"]
            res = "fail" if e["status"] == "struck_off" else "pass" if e["status"] == "active" else "not_found"
            add(Check("company_registration", res, {"status": e["status"], "age_months": e.get("age_months", -1)},
                      f"Company status {e['status']}, registered {e.get('age_months', '?')} months ago", e["source"], e.get("url"), now))
        else:
            add(Check("company_registration", "not_checked", {"status": "not_provided"}, "no company number provided"))
        # debarment (always checkable: list snapshot)
        deb = self.provider.debarment()
        on = any(fuzz.token_set_ratio(n.lower(), vendor_name.lower()) >= 95 for n in deb["names"])
        add(Check("debarment", "fail" if on else "pass", {"listed": on}, "listed" if on else "not on list", deb["source"], deb.get("url"), now))
        # court cases
        if reg and reg.get("court_cases"):
            e = reg["court_cases"]
            add(Check("court_cases", "fail" if e["cheating_cases"] else "pass", {"cases": e["cheating_cases"]},
                      f"{e['cheating_cases']} relevant case(s) on record", e["source"], e.get("url"), now))
        else:
            add(Check("court_cases", "not_checked"))
        # certificates
        certs = (reg or {}).get("certificates")
        if certs:
            ok = sum(c["found"] for c in certs)
            add(Check("certificates", "pass" if ok == len(certs) else "fail", {"claimed": len(certs), "checked": len(certs), "verified": ok},
                      f"{ok} of {len(certs)} certificates found at issuer", certs[0]["source"], certs[0].get("url"), now))
        else:
            add(Check("certificates", "not_checked", {"claimed": 0, "checked": 0, "verified": 0}, "no certificates claimed"))
        # bank name
        if reg and reg.get("bank_letter"):
            score = fuzz.token_set_ratio(reg["bank_letter"]["holder"].lower(), vendor_name.lower())
            add(Check("bank_name_match", "pass" if score >= 90 else "fail", {"score": score}, f"bank holder name match {score}%", reg["bank_letter"]["source"], None, now))
        else:
            add(Check("bank_name_match", "not_checked", evidence="no bank letter"))
        # domain age / email domain / address
        if reg and reg.get("domain"):
            e = reg["domain"]
            add(Check("domain_age", "pass" if e["age_days"] >= 180 else "fail", {"age_days": e["age_days"]}, f"domain {e['age_days']} days old", e["source"], e.get("url"), now))
        else:
            add(Check("domain_age", "not_checked", {"age_days": -1}))
        email_type = None
        if identity.get("email"):
            dom = identity["email"].split("@")[-1].lower()
            email_type = "free_webmail" if dom in _FREE_MAIL else "company"
            add(Check("email_domain", "fail" if email_type == "free_webmail" else "pass", {"type": email_type}, dom, "bid document email address", None, now))
        elif reg and reg.get("email_domain"):
            email_type = reg["email_domain"]["type"]
            add(Check("email_domain", "fail" if email_type == "free_webmail" else "pass", {"type": email_type}, email_type, reg["email_domain"]["source"], None, now))
        else:
            add(Check("email_domain", "not_checked"))
        if reg and reg.get("address") and reg["address"]["type"] != "not_verifiable":
            e = reg["address"]
            add(Check("address", "fail" if e["type"] == "residential" else "pass", {"type": e["type"]}, f"address land use: {e['type']}", e["source"], e.get("url"), now))
        else:
            add(Check("address", "not_checked", {"type": "not_verifiable"}))
        # document forensics
        edited = pdf_edited_after_signing(pdf_meta)
        if edited is None:
            add(Check("document_forensics", "not_checked", evidence="no PDF metadata"))
        else:
            add(Check("document_forensics", "fail" if edited else "pass", {"edited": edited}, "ModDate after CreationDate" if edited else "not modified", "PDF metadata", None, now))
        # price sanity
        peers = [p for p in (peer_totals or []) if p]
        dev = 0.0
        if quoted_total and len(peers) >= 2:
            med = statistics.median(peers)
            dev = round((quoted_total - med) / med * 100, 1)
            add(Check("price_sanity", "fail" if dev <= -35 else "pass", {"deviation_pct": dev}, f"{dev:+.1f}% vs peer median", "A3 peer bids (computed)", None, now))
        else:
            add(Check("price_sanity", "not_checked", evidence="fewer than 2 peer bids"))
        refs = (reg or {}).get("references_verified", 0)
        add(Check("references", "pass" if refs else "not_checked", {"verified": refs}, f"{refs} references confirmed", "user-confirmed references" if refs else None, None, now))

        by = {c.type: c for c in checks}
        applicable = [c for c in checks if c.type != "references"]
        pct = round(100 * sum(c.result in ("pass", "fail") for c in applicable) / len(applicable))
        cert = by["certificates"].value
        row = {
            "gst_status": by["tax_registration"].value.get("status", "not_provided"),
            "company_status": by["company_registration"].value.get("status", "not_provided"),
            "company_age_months": by["company_registration"].value.get("age_months", -1),
            "domain_age_days": by["domain_age"].value.get("age_days", -1),
            "email_domain_type": email_type or "company",
            "address_type": by["address"].value.get("type", "not_verifiable"),
            "references_verified": refs, "checks_completed_pct": pct, "price_deviation_pct": dev,
            "pdf_metadata_edited": int(bool(by["document_forensics"].value.get("edited"))),
            "on_debarment_list": int(by["debarment"].result == "fail"),
            "fraud_court_cases": by["court_cases"].value.get("cases", 0),
            "bank_name_mismatch": int(by["bank_name_match"].result == "fail"),
            "certificates_claimed": cert.get("claimed", 0), "certificates_checked": cert.get("checked", 0),
            "certificates_verified": cert.get("verified", 0),
        }
        label, codes = vendor_label(row)

        check_src = {}
        for c in checks:
            if c.result in ("pass", "fail", "not_found") and c.source_name:
                check_src[c.type] = book.add({"type": "registry", "description": c.source_name, "url": c.source_url, "checked_at": c.checked_at})
        code_check = {"DEBARRED": "debarment", "GST_CANCELLED": "tax_registration", "COMPANY_STRUCK_OFF": "company_registration",
                      "BANK_NAME_MISMATCH": "bank_name_match", "FRAUD_CASE_ON_RECORD": "court_cases", "CERTIFICATE_NOT_FOUND_AT_ISSUER": "certificates",
                      "COMPANY_UNDER_12_MONTHS": "company_registration", "DOMAIN_UNDER_180_DAYS": "domain_age", "FREE_WEBMAIL": "email_domain",
                      "RESIDENTIAL_ADDRESS": "address", "PDF_EDITED_AFTER_SIGNING": "document_forensics", "PRICE_FAR_BELOW_PEERS": "price_sanity"}
        reasons = []
        for code in codes:
            ct = code_check.get(code)
            reasons.append({"code": OUTPUT_CODE.get(code, code), "text": REASON_TEXT[code], "severity": "hard" if code in HARD else "soft",
                            "source_ids": [check_src[ct]] if ct in check_src else [], "checked_at": by[ct].checked_at if ct else now})

        model, card = load_model("vendor_risk_rank")
        ml_score = None
        if model is not None:
            from app.ml.train import calibrated
            probs = model.predict_proba(pd.DataFrame([row]))[0]
            ml_score = round(float(calibrated(model, probs[list(model.classes_).index("HIGH_RISK")])[0]), 3)
        else:
            warnings.append("Vendor-risk ranking model unavailable or failed its gate; label from rules only.")

        next_steps = []
        if label == "UNVERIFIED":
            for step, subj in [("Request GST and company registration certificates", "registration documents"),
                               ("Request a bank letter on bank letterhead", "bank letter"),
                               ("Request two client references for similar supplies", "references"),
                               ("Propose a video call or factory visit", "video call / site visit"),
                               ("Suggest a trial order or a bank guarantee", "trial order / bank guarantee")]:
                draft = {"subject": f"Request for {subj}: {vendor_name}",
                         "body": f"Dear {vendor_name},\n\nAs part of our standard vendor onboarding, please share {subj} at your earliest convenience.\n\nRegards"}
                llm_draft = _llm_draft(vendor_name, step, subj, run_id)
                if llm_draft is not None:
                    draft = llm_draft["draft"]
                    llm_results.append(llm_draft["res"])
                next_steps.append({"text": step, "email_draft": draft})

        checks_out = [{"type": c.type, "result": c.result, "value": c.value, "evidence": c.evidence, "source_name": c.source_name,
                       "source_url": c.source_url, "checked_at": c.checked_at, "provider": c.provider,
                       "source_ids": [check_src[c.type]] if c.type in check_src else []} for c in checks]
        summary = {"VERIFIED": f"{vendor_name}: Verified ({pct}% of checks completed).",
                   "HIGH_RISK": f"{vendor_name}: High risk. {len(reasons)} red flag(s): " + "; ".join(r["text"] for r in reasons[:3]) + ".",
                   "UNVERIFIED": f"{vendor_name}: Unverified. Only {pct}% of checks could be completed; see next steps."}[label]
        status = "needs_human" if label == "UNVERIFIED" or conflicts else "ok"
        conf = 0.9 if label != "UNVERIFIED" else 0.65
        result = {"vendor": vendor_name, "label": label, "reasons": reasons, "checks": checks_out, "checks_completed_pct": pct,
                  "ml_risk_score": ml_score, "identity": {k: v for k, v in identity.items()}, "identity_source_ids": id_sources,
                  "next_steps": next_steps,
                  "rule_inputs": {("cheating_court_cases" if k == "fraud_court_cases" else k): v for k, v in row.items()},
                  "registry_snapshot": getattr(self.provider, "snapshot_date", None)}
        meta = RunMeta(models=["vendor_risk_rank@1.0.0"] if ml_score is not None else [],
                       latency_ms=int((time.perf_counter() - t0) * 1000))
        if llm_results:                                    # LLM path used: merge cost/tokens, confidence per 12.5
            from app.llm.router import merge_meta
            from app.trust.confidence import raw_confidence
            meta = RunMeta(**{**merge_meta(llm_results, meta.model_dump()), "latency_ms": meta.latency_ms})
            ver = [x["verified"] for x in book.items if x.get("type") == "document"]
            conf = min(conf, raw_confidence(citations=sum(ver) / len(ver) if ver else None, method="rules", completeness=pct / 100))
        return Envelope(agent=self.agent_id, agent_version=self.version, run_id=run_id,
                        subject={"type": "vendor", "id": vendor_name, "code": vendor_name}, status=status, summary=summary,
                        result=result, confidence=conf, confidence_band=band(conf),
                        handoff_reason="Unverified vendor: next steps need your action." if label == "UNVERIFIED" else (
                            "Identity fields conflict across documents." if conflicts else None),
                        sources=book.items, warnings=warnings, run_meta=meta)
