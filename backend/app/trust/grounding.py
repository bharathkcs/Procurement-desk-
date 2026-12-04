"""Grounding helpers shared by the LLM paths of every agent (spec 12.1, 12.4).

- `page_sources` turns a parsed document into <source> blocks for the router. Only *clean* lines are used:
  text flagged as suspicious (hidden, tiny, addressed to AI) never enters an LLM context (BR-23).
- `locate` maps a quote returned by a model back to the exact document line (page, line, bbox) using the
  citation matcher; a quote that is not on a clean line of the document is not verified and returns None.
"""
from __future__ import annotations

import re

from app.config import get_settings
from app.llm.router import Source
from app.parsing.pdf import Line, ParsedDocument
from app.trust.citations import match_score, normalise


def page_sources(doc: ParsedDocument, pages: list[int] | None = None, prefix: str = "P") -> list[Source]:
    out = []
    for p in doc.pages:
        if pages is not None and p.number not in pages:
            continue
        lines = [l for l in doc.clean_lines() if l.page == p.number]
        if not lines:
            continue
        out.append(Source(id=f"{prefix}{p.number}", text="\n".join(l.text for l in lines), file=doc.filename, page=p.number,
                          lines=f"{lines[0].n}-{lines[-1].n}"))
    return out


def source_page(source_id: str | None, prefix: str = "P") -> int | None:
    if source_id and source_id.startswith(prefix) and source_id[len(prefix):].isdigit():
        return int(source_id[len(prefix):])
    return None


def _candidates(doc: ParsedDocument) -> list[Line]:
    clean = doc.clean_lines(drop_boilerplate=False)
    out = list(doc.logical_lines()) + clean
    for a, b in zip(clean, clean[1:]):                     # a quote may wrap onto the next physical line
        if a.page == b.page:
            bb = (min(a.bbox[0], b.bbox[0]), a.bbox[1], max(a.bbox[2], b.bbox[2]), b.bbox[3])
            out.append(Line(a.page, a.n, f"{a.text} {b.text}", bb, n_end=b.n))
    return out


def locate(quote: str | None, doc: ParsedDocument, page: int | None = None) -> Line | None:
    """Best clean line (or pair of lines) containing `quote`, or None if it is not verifiable."""
    if not quote or not normalise(quote):
        return None
    thr = get_settings().citation_match_threshold
    best, best_key = None, None
    for ln in _candidates(doc):
        sc = match_score(quote, ln.text)
        if sc < thr:
            continue
        # prefer the stated page, then the tightest line (shortest text that still contains the quote)
        key = (sc, ln.page == page, ln.n_end is None, -len(ln.text))
        if best_key is None or key > best_key:
            best, best_key = ln, key
    return best


def verified_in(quote: str | None, text: str) -> bool:
    return bool(quote) and match_score(quote, text) >= get_settings().citation_match_threshold


_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_PCT = re.compile(r"(?<![\d.])\d+(?:\.\d+)?\s?%")


def new_figures(text: str, corpus: str) -> list[str]:
    """Dates (YYYY-MM-DD) and percentages in `text` that are not written in `corpus`. The numeric verifier checks
    numbers one by one, so a made-up date whose parts occur elsewhere would pass it; these are checked verbatim."""
    flat = corpus.replace(" %", "%")
    return [m.group(0) for rx in (_DATE, _PCT) for m in rx.finditer(text) if m.group(0).replace(" %", "%") not in flat]
