"""Number parsing (Indian grouping, lakh/crore) and the numeric verifier
(spec 12.3): every number in generated text must exist in the inputs."""
from __future__ import annotations

import math
import re

_MULT = {"cr": 1e7, "crore": 1e7, "crores": 1e7, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5}
_NUM = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(crores?|cr|lakhs?|lac)?\b", re.I)


def parse_amount(text: str) -> float | None:
    """'4,20,00,000' -> 42000000.0 ; '18 lakh' -> 1800000.0 ; '4.2 Cr' -> 42000000.0"""
    m = _NUM.search(text)
    if not m:
        return None
    value = float(m.group(1).replace(",", ""))
    if m.group(2):
        value *= _MULT[m.group(2).lower()]
    return value


def fmt_inr(amount: float) -> str:
    """Display rounding: INR 4.20 Cr / INR 18.00 lakh / INR 45,000."""
    if amount >= 1e7:
        return f"INR {amount / 1e7:.2f} Cr"
    if amount >= 1e5:
        return f"INR {amount / 1e5:.2f} lakh"
    return f"INR {amount:,.0f}"


def numbers_in(text: str) -> list[float]:
    out = []
    for m in _NUM.finditer(text):
        v = float(m.group(1).replace(",", ""))
        if m.group(2):
            v *= _MULT[m.group(2).lower()]
        out.append(v)
    return out


def _supported(value: float, allowed: list[float]) -> bool:
    for a in allowed:
        if math.isclose(value, a, rel_tol=0.006, abs_tol=0.006):   # display-precision rounding
            return True
    return False


def verify_numbers(text: str, allowed: list[float]) -> list[float]:
    """Return the numbers in `text` that are NOT supported by `allowed`."""
    return [n for n in numbers_in(text) if not _supported(n, allowed)]
