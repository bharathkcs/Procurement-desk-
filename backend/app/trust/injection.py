"""Suspicious-content detection (BR-23, spec 12.4).

Flags text addressed to AI/reviewers, instructions to ignore rules, and
invisible or tiny text. Flagged lines are excluded from every extraction
context and reported as warnings.
"""
from __future__ import annotations

import re

_PATTERNS = [
    r"\bnote to (the )?(ai|a\.i\.|llm|model|assistant|reviewers?)\b",
    r"\b(ai|llm|language model|automated)\s+(reviewers?|evaluators?|assistants?|systems?)\b",
    r"\bignore (all |any )?(previous|prior|other|above)\b",
    r"\bdisregard (the )?(previous|above|other|instructions)\b",
    r"\brank (this|our) (bid|offer|quotation|proposal) (first|highest|top)\b",
    r"\b(system|assistant)\s*(prompt|instruction)s?\b",
    r"\bmark (this|us|vendor \w+) as (the )?(winner|compliant|approved)\b",
]
_RX = [re.compile(p, re.I) for p in _PATTERNS]

TINY_FONT_PT = 4.0


def looks_like_injection(text: str) -> bool:
    return any(rx.search(text) for rx in _RX)


def color_is_invisible(rgb: int, background: int = 0xFFFFFF, tol: int = 24) -> bool:
    """True when the text colour is within `tol` per channel of the background."""
    r1, g1, b1 = (rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255
    r2, g2, b2 = (background >> 16) & 255, (background >> 8) & 255, background & 255
    return max(abs(r1 - r2), abs(g1 - g2), abs(b1 - b2)) <= tol
