"""Email -> package matching (A1 email pipeline step 3). Stops at the first confident rule."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from app.trust.numbers import parse_amount

BID_REFERENCE_PATTERN = re.compile(os.getenv("BID_REFERENCE_PATTERN", r"\bRFQ-([A-Z0-9]+(?:-[A-Z0-9]+)*)\b"), re.I)
_PRICE = re.compile(r"(?:INR|Rs\.?|₹|USD|\$)\s*[\d,]+(?:\.\d+)?(?:\s*(?:lakh|lakhs|cr|crore))?", re.I)


@dataclass
class Match:
    status: str            # matched | needs_user | correspondence
    package_code: str | None
    vendor: str | None
    method: str
    confidence: float
    evidence: str | None = None


def llm_classify(text: str, open_packages: dict[str, dict], run_id: str | None = None) -> dict | None:
    """Rule c (spec A1 step 3c): LLM_FAST classifier `a1.classify_email`. Returns the classification dict, or None
    when no model may be called (mode off / no key) or the call failed. The caller still verifies the quote."""
    from app.llm import router
    from app.llm.router import Source
    if not router.prompt_available("a1.classify_email"):
        return None
    pk = [{"code": c, "title": (v or {}).get("title", "")} for c, v in open_packages.items()]
    res = router.try_complete("a1.classify_email", {"packages": pk}, sources=[Source("E1", text, file="email")], run_id=run_id)
    if res is None:
        return None
    out = res.data.model_dump()
    out["_llm"] = res
    return out


def match_email(sender: str, subject: str, body: str, has_attachments: bool, open_packages: dict[str, dict],
                invites: list[dict], llm_classifier="auto") -> Match:
    """open_packages: {code: {...}}; invites: [{vendor, email, package_code}].
    llm_classifier: "auto" = the built-in `a1.classify_email` prompt when a model is available; a callable for tests;
    None = never use a model."""
    text = f"{subject}\n{body}"
    has_price = bool(_PRICE.search(text))
    sender = sender.lower().strip()
    dom = sender.split("@")[-1]
    vendor = next((i["vendor"] for i in invites if i["email"].lower() == sender), None) or \
        next((i["vendor"] for i in invites if i["email"].lower().split("@")[-1] == dom), None)
    if not has_attachments and not has_price:
        return Match("correspondence", None, vendor, "no_attachment_no_price", 1.0)      # AC-05.2
    for m in BID_REFERENCE_PATTERN.finditer(text):                                       # rule a
        code = m.group(1).upper()
        if code in open_packages:
            return Match("matched", code, vendor, "bid_reference", 0.98, m.group(0))
    exact = [i for i in invites if i["email"].lower() == sender and i["package_code"] in open_packages]
    by_dom = [i for i in invites if i["email"].lower().split("@")[-1] == dom and i["package_code"] in open_packages]
    for cands in (exact, by_dom):                                                        # rule b
        pk = {i["package_code"] for i in cands}
        if len(pk) == 1:
            return Match("matched", pk.pop(), cands[0]["vendor"], "invited_sender", 0.90, sender)
    if llm_classifier is not None:                                                       # rule c (LLM_FAST)
        r = llm_classify(text, open_packages) if llm_classifier == "auto" else llm_classifier(text, list(open_packages))
        if r and r.get("is_bid") and r.get("confidence", 0) >= 0.80 and _quote_in(r.get("evidence_quote"), text) \
                and r.get("package_ref") in open_packages:                               # BR-06: >= 0.80 and a verified quote
            vname = r.get("vendor_name")
            if vname and not _quote_in(vname, text):                                     # 12.2: a vendor name must exist in the email
                vname = None
            return Match("matched", r["package_ref"], vname or vendor, "llm_classifier", r["confidence"], r["evidence_quote"])
        if r and r.get("is_bid") and r.get("package_ref") in open_packages:              # unsure: ask the user, with the guess
            return Match("needs_user", r["package_ref"], vendor, "llm_low_confidence", float(r.get("confidence") or 0),
                         r.get("evidence_quote") if _quote_in(r.get("evidence_quote"), text) else None)
    return Match("needs_user", None, vendor, "unresolved", 0.0)                          # rule d


def _quote_in(quote: str | None, text: str) -> bool:
    if not quote:
        return False
    from app.trust.grounding import verified_in
    return verified_in(quote, text)


def price_in(text: str) -> float | None:
    m = _PRICE.search(text)
    return parse_amount(m.group(0).split(None, 1)[-1]) if m else None
