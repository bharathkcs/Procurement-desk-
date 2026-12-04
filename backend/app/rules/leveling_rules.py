"""Deterministic rules for A3 Bid Leveling: clause classification, amount
parsing, adders (BR-20), anomalies (BR-24) and ranking (BR-21).

The spec has an LLM extract clauses and these rules compute everything
numeric. Until the LLM layer exists, `classify_clause` is the extractor; it
is evaluated against datasets/bid_clauses (see tests/test_a3_datasets.py)."""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass

import numpy as np

from app.trust.numbers import parse_amount

INCLUSION, EXCLUSION, CONDITION, NEUTRAL = "INCLUSION", "EXCLUSION", "CONDITION", "NEUTRAL"

# amount with an explicit currency marker only (avoids picking up "15 kV, 25 kA")
_MONEY = re.compile(r"(?:INR|Rs\.?|₹)\s*([\d,]+(?:\.\d+)?)(?:\s*(crores?|cr|lakhs?|lac))?", re.I)


def money_amounts(text: str) -> list[float]:
    out = []
    for m in _MONEY.finditer(text):
        v = parse_amount(m.group(0).split(None, 1)[-1] if " " in m.group(0) else m.group(1))
        raw = m.group(1).replace(",", "")
        if not raw or raw == ".":
            continue
        val = float(raw)
        if m.group(2):
            val *= {"cr": 1e7, "crore": 1e7, "crores": 1e7, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5}[m.group(2).lower()]
        out.append(val)
    return out


# ---------------------------------------------------------------- categories
# Order matters: the first matching category wins.
_CATEGORY_RULES: list[tuple[str, re.Pattern]] = [
    ("boilerplate",      re.compile(r"\b(thank you|thank\b|pleased to (quote|submit)|enquiry|inquiry|regards|appreciate|look forward|contact the undersigned|valued order)\b", re.I)),
    ("warranty",         re.compile(r"\b(warranty|(?<!bank )guarantee)\b", re.I)),
    ("price_validity",   re.compile(r"\b(valid|validity|open for acceptance|lapses)\b", re.I)),
    ("price_escalation", re.compile(r"\b(price variation|variation as per|escalation|prices? (are |is )?(firm|fixed)|firm (and fixed )?(till|until)|ieema|adjusted per)\b", re.I)),
    ("payment_terms",    re.compile(r"\b(payment|advance|proforma)\b", re.I)),
    ("technical_deviation", re.compile(r"\b(deviations?|standard design|based on our|exception to clause|differs from clause|in-house standard)\b", re.I)),
    ("taxes",            re.compile(r"\b(gst|taxes|tax|duties|vat)\b", re.I)),
    ("insurance",        re.compile(r"\binsurance\b", re.I)),
    ("training",         re.compile(r"\btraining\b", re.I)),
    ("civil_works",      re.compile(r"\b(civil works?|civil foundations?|trench\w*|foundations?|excavation)\b", re.I)),
    ("spares",           re.compile(r"\bspares?\b|\bspare parts\b", re.I)),
    ("fat",              re.compile(r"\b(factory acceptance|fat)\b", re.I)),
    ("freight",          re.compile(r"\b(freight|transport\w*|carriage|ex-?works|for site|logistics|unloading|offloading|shifting at site|"
                                    r"delivery to (the )?(job|project )?site|delivered (at|to) site|works gate)\b", re.I)),
    ("testing_commissioning", re.compile(r"\b(commission\w*|site testing|testing at site|test and commission)\b", re.I)),
    ("installation",     re.compile(r"\b(installation|install|erection)\b", re.I)),
    ("documentation",    re.compile(r"\b(manuals?|documentation|as-?built|drawings? (will|shall))\b", re.I)),
    ("accessories",      re.compile(r"\b(kits?|accessor\w+|termination|glands?|lugs)\b", re.I)),
    ("delivery",         re.compile(r"\b(delivery|dispatch|shipment|ship the|lead time)\b", re.I)),
]

_EXCL = re.compile(
    r"(not included|\bexcluded?\b|\bexcl\b|\bextra\b|charged separately|charged at|will be charged|will be added|added at|billed|invoiced|in addition|additional(ly)?\b(?! cost)|"
    r"at (an )?additional cost|in (the )?(buyer|client|customer|purchaser)'?s? (scope|account)|"
    r"(?<!witnessed )(?<!inspected )(?<!approved )by (the )?(customer|client|buyer|purchaser|others)|"
    r"(customer|client|buyer|purchaser)'?s? (responsibility|account|scope)|not in (our|vendor'?s?) scope|outside (our|the) scope|"
    r"can be (offered|deputed|supplied|ordered)|may be ordered|on request|at actuals|on actuals|supervis\w+ only|"
    r"will be quoted separately|optional|to be (arranged|provided|done) by|ex-?works|does not cover|not (a )?part of|not covered|not quoted)", re.I)
_INCL = re.compile(r"(\bincluded\b|\binclusive\b|\bincludes\b|free of (charge|cost)|at no (extra |additional )?cost|\bin our scope\b|\bfor site\b|"
                   r"\bfirm\b|\bfixed\b|part of (the |our |this )?(price|supply|contract|offer)|bundled|within (our|the) (price|contract|scope)|"
                   r"covered (within|by us|in)|is covered|supplied with|\bis provided\b|we will (install|test|commission)|our engineers will|"
                   r"delivered at site|as part of)", re.I)
_NOT_INCL = re.compile(r"\bnot (been )?included\b|\bnot inclusive\b", re.I)


@dataclass
class Clause:
    clause_type: str
    category: str
    amount: float | None


def classify_clause(text: str, spec_warranty_months: float | None = 60) -> Clause:
    category = "technical_statement"
    for cat, rx in _CATEGORY_RULES:
        if rx.search(text):
            category = cat
            break
    amts = money_amounts(text)
    amount = amts[0] if amts else None

    if category in ("boilerplate", "technical_statement"):
        return Clause(NEUTRAL, category, amount)
    if category in ("price_validity", "payment_terms", "delivery", "documentation", "technical_deviation"):
        if category == "documentation" and _EXCL.search(text) and amount is not None:
            return Clause(EXCLUSION, category, amount)
        return Clause(CONDITION, category, amount)
    if category == "price_escalation":
        if re.search(r"\b(firm|fixed|not subject to (escalation|variation))\b", text, re.I):
            return Clause(INCLUSION, category, amount)
        return Clause(CONDITION, category, amount)
    if category == "warranty":
        months = [float(n) for n in re.findall(r"(\d+(?:\.\d+)?)\s*months?", text, re.I)]
        years = [float(n) * 12 for n in re.findall(r"(\d+(?:\.\d+)?)\s*years?", text, re.I)]
        nums = months + years
        if re.search(r"whichever is earlier", text, re.I) or (nums and spec_warranty_months and min(nums) < spec_warranty_months):
            return Clause(CONDITION, category, amount)
        return Clause(INCLUSION, category, amount)

    # scope-type categories: explicit exclusion beats inclusion
    if _NOT_INCL.search(text) or (_EXCL.search(text) and not re.search(r"\binclusive of all\b", text, re.I)):
        return Clause(EXCLUSION, category, amount)
    if _INCL.search(text):
        return Clause(INCLUSION, category, amount)
    return Clause(NEUTRAL, category, amount)


# ---------------------------------------------------------------- adders (BR-20)
def adder_for(vendor_amount: float | None, peer_amounts: list[float]) -> tuple[float | None, str]:
    if vendor_amount is not None:
        return vendor_amount, "vendor_stated"
    peers = [p for p in peer_amounts if p is not None]
    if len(peers) >= 2:
        return float(statistics.median(peers)), "peer_median"
    return None, "unpriced"


# ---------------------------------------------------------------- anomalies (BR-24)
MIN_LOG_SCALE = 0.10   # ~10% ordinary vendor price dispersion; stops tiny peer MADs inflating z


def robust_z(log_values: np.ndarray, x: float, min_scale: float = MIN_LOG_SCALE) -> float:
    med = np.median(log_values)
    mad = np.median(np.abs(log_values - med))
    scale = max(1.4826 * mad, min_scale)
    return float((x - med) / scale)


def detect_line_anomalies(rows: list[dict], z_threshold: float = 3.5) -> dict[str, str]:
    """rows: dicts with line_id, vendor, scope_item, spec_quantity, quoted_quantity, unit_price.
    Returns {line_id: anomaly_type}. Peers = other vendors quoting the same scope item."""
    by_scope: dict[str, list[dict]] = {}
    for r in rows:
        by_scope.setdefault(r["scope_item"], []).append(r)
    flags: dict[str, str] = {}
    for scope, grp in by_scope.items():
        for r in grp:
            if r["spec_quantity"] is not None and r["quoted_quantity"] != r["spec_quantity"]:
                flags[r["line_id"]] = "quantity_error"
                continue
            peers = [p for p in grp if p["vendor"] != r["vendor"] and p["unit_price"] > 0
                     and p["quoted_quantity"] == p["spec_quantity"]]
            if len(peers) < 3 or r["unit_price"] <= 0:
                continue
            logs = np.log([p["unit_price"] for p in peers])
            z = robust_z(logs, float(np.log(r["unit_price"])))
            if abs(z) > z_threshold:
                flags[r["line_id"]] = "too_low" if z < 0 else "too_high"
    return flags


# ---------------------------------------------------------------- ranking (BR-21)
def rank_vendors(vendors: list[dict], tie_band_pct: float = 1.0) -> list[dict]:
    """vendors: {name, leveled_total, delivery_weeks, validity_days, eligible}. Eligible first,
    by leveled total; ties within `tie_band_pct` of the cheapest broken by delivery then validity."""
    elig = sorted([v for v in vendors if v["eligible"]], key=lambda v: v["leveled_total"])
    if not elig:
        return []
    best = elig[0]["leveled_total"]
    band = [v for v in elig if v["leveled_total"] <= best * (1 + tie_band_pct / 100)]
    rest = [v for v in elig if v not in band]
    band.sort(key=lambda v: (v["delivery_weeks"] if v["delivery_weeks"] is not None else 1e9,
                             -(v["validity_days"] or 0), v["leveled_total"]))
    return band + rest
