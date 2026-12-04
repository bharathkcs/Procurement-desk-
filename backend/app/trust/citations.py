"""Citation verifier (spec 12.1): a quote is only shown if it is found,
fuzzily (>= CITATION_MATCH_THRESHOLD), on the page it is attributed to."""
from __future__ import annotations

import re

from rapidfuzz import fuzz

from app.config import get_settings
from app.parsing.pdf import Line, ParsedDocument


def normalise(text: str) -> str:
    text = text.replace("­", "")                 # soft hyphen
    text = re.sub(r"-\s*\n\s*", "", text)             # hyphenation at line breaks
    return re.sub(r"\s+", " ", text).strip().lower()


def match_score(quote: str, page_text: str) -> float:
    q, p = normalise(quote), normalise(page_text)
    if not q or not p:
        return 0.0
    if q in p:
        return 1.0
    return fuzz.partial_ratio(q, p) / 100.0


def verify_quote(quote: str, doc: ParsedDocument, page: int) -> tuple[bool, float]:
    pg = next((p for p in doc.pages if p.number == page), None)
    if pg is None:
        return False, 0.0
    score = match_score(quote, pg.clean_text)       # suspicious text can never be cited
    return score >= get_settings().citation_match_threshold, round(score, 3)


def source_for_line(source_id: str, doc: ParsedDocument, line: Line, quote: str | None = None) -> dict:
    """Build an envelope `sources[]` entry, verifying the quote first."""
    quote = quote if quote is not None else line.text
    ok, score = verify_quote(quote, doc, line.page)
    return {
        "id": source_id, "type": "document", "document_id": doc.sha256[:16], "filename": doc.filename,
        "page": line.page, "line_start": line.n, "line_end": line.n_end or line.n, "bbox": list(line.bbox),
        "quote": quote, "verified": ok, "match_score": score,
    }
