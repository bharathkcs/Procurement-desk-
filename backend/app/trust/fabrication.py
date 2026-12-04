"""No-fabrication guard (spec 12.2).

- Entity-typed fields (vendor_name, manufacturer, product_name, model_number, standard, url, certificate_no,
  tax_id) must match text present in the inputs with a fuzzy score >= 95 after normalisation.
- Free text is scanned for model-number-like tokens (`[A-Z0-9][A-Z0-9-/.]{3,}` with at least one digit),
  URLs and currency amounts; each must occur in the inputs.
- Failures are removed and logged as FABRICATION_BLOCKED with the offending string.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from app.trust.numbers import numbers_in

log = logging.getLogger("trust.fabrication")

ENTITY_FIELDS = {"vendor_name", "manufacturer", "product_name", "model_number", "standard", "url", "certificate_no", "tax_id"}
_MODEL_NO = re.compile(r"(?<![\w/.-])(?=[A-Z0-9\-/.]*\d)[A-Z0-9][A-Z0-9\-/.]{3,}(?![\w/-])")
_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_CURRENCY = re.compile(r"(?:INR|Rs\.?|₹|USD|\$|EUR|€)\s*[\d,]+(?:\.\d+)?(?:\s*(?:crores?|cr|lakhs?|lac))?", re.I)


def _norm(s: str) -> str:
    return re.sub(r"[\s\-_/.,]+", " ", s).strip().lower()


@dataclass
class GuardReport:
    blocked: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.blocked


def entity_supported(value: str, corpus: str, threshold: float = 95.0) -> bool:
    v, c = _norm(value), _norm(corpus)
    if not v:
        return True
    if v in c:
        return True
    return fuzz.partial_ratio(v, c) >= threshold


def check_fields(fields: dict, corpus: str) -> GuardReport:
    """Entity-typed fields must exist in the inputs. Non-entity fields are ignored here."""
    rep = GuardReport()
    for k, v in fields.items():
        if k in ENTITY_FIELDS and isinstance(v, str) and v.strip() and not entity_supported(v, corpus):
            rep.blocked.append({"field": k, "value": v, "code": "FABRICATION_BLOCKED"})
            log.warning("FABRICATION_BLOCKED field=%s value=%r", k, v)
    return rep


def unsupported_tokens(text: str, corpus: str) -> list[str]:
    """Model-number-like tokens, URLs and currency amounts in `text` that do not occur in `corpus`."""
    cn, cl = _norm(corpus), corpus.lower()
    bad: list[str] = []
    for m in _MODEL_NO.finditer(text):
        tok = m.group(0).rstrip(".")
        if re.fullmatch(r"[\d,./-]+", tok):                 # plain numbers are the numeric verifier's job (12.3)
            continue
        if _norm(tok) not in cn:
            bad.append(tok)
    for m in _URL.finditer(text):
        if m.group(0).rstrip(".,").lower() not in cl:
            bad.append(m.group(0))
    corpus_amounts = numbers_in(corpus)
    for m in _CURRENCY.finditer(text):
        amts = numbers_in(m.group(0))
        if amts and not any(abs(a - b) <= max(1.0, 0.006 * b) for a in amts for b in corpus_amounts):
            bad.append(m.group(0))
    return list(dict.fromkeys(bad))


def guard_text(text: str, corpus: str) -> tuple[str, GuardReport]:
    """Remove sentences that carry an unsupported entity token; report each removal."""
    rep = GuardReport()
    kept = []
    for sent in re.split(r"(?<=[.!?])\s+", text.strip()):
        bad = unsupported_tokens(sent, corpus)
        if bad:
            for b in bad:
                rep.blocked.append({"value": b, "sentence": sent, "code": "FABRICATION_BLOCKED"})
                log.warning("FABRICATION_BLOCKED %r", b)
            continue
        kept.append(sent)
    return " ".join(kept), rep
