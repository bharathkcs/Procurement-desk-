"""Verdict engine for A4 (BR-30..BR-33). Pure functions, fully deterministic."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from app.config import load_yaml
from app.rules.units import IncompatibleUnits, compare, fmt, isclose

COMPLIES, DEVIATES, MISSING, NEEDS_REVIEW = "COMPLIES", "DEVIATES", "MISSING", "NEEDS_REVIEW"


@dataclass
class Verdict:
    verdict: str
    rule: str


def _blank(v) -> bool:
    if v is None:
        return True
    if isinstance(v, float) and math.isnan(v):
        return True
    return str(v).strip() == "" or str(v).strip().lower() in {"nan", "none", "null"}


def is_not_provided(text: str | None) -> bool:
    """BR-31: 'to follow', 'TBD' ... count as missing."""
    if _blank(text):
        return True
    t = str(text).lower()
    return any(p in t for p in load_yaml("enums.yaml")["not_provided_phrases"])


def ip_rank(code: str) -> int | None:
    ranks = load_yaml("enums.yaml")["ip_rating_rank"]
    return ranks.get(re.sub(r"\s+", "", str(code)).upper())


def _norm_standard(s: str) -> str:
    return re.sub(r"[\s_]+", " ", str(s)).strip().upper()


def decide(operator: str, spec_value, spec_unit, sub_value, sub_unit) -> Verdict:
    """Single entry point used by A4 and by the 360-case dataset test."""
    if _blank(sub_value) or is_not_provided(sub_value):
        what = "value not found in submittal" if _blank(sub_value) else f"'{sub_value}' counts as not provided"
        return Verdict(MISSING, what)

    if operator in ("min", "max", "equals"):
        try:
            c = compare(float(spec_value), spec_unit, float(sub_value), sub_unit)
        except IncompatibleUnits as e:
            return Verdict(NEEDS_REVIEW, f"incompatible units: {e}")
        except (TypeError, ValueError):
            return Verdict(NEEDS_REVIEW, f"non-numeric value '{sub_value}'")
        s, u = c.spec_base, c.sub_base                       # decide in base units
        sd, ud, lab = c.spec_disp, c.sub_disp, c.disp_unit    # explain in the spec's own unit
        if operator == "min":
            ok = u >= s or isclose(u, s)
            return Verdict(COMPLIES if ok else DEVIATES, f"{fmt(ud)} {'>=' if ok else '<'} {fmt(sd)} {lab}")
        if operator == "max":
            ok = u <= s or isclose(u, s)
            return Verdict(COMPLIES if ok else DEVIATES, f"{fmt(ud)} {'<=' if ok else '>'} {fmt(sd)} {lab}")
        ok = isclose(u, s)
        return Verdict(COMPLIES if ok else DEVIATES, f"{fmt(ud)} {'==' if ok else '!='} {fmt(sd)} {lab}")

    if operator == "one_of_or_better":
        rs, ru = ip_rank(spec_value), ip_rank(sub_value)
        if rs is None or ru is None:
            return Verdict(NEEDS_REVIEW, f"rating not in ordinal table: {spec_value} / {sub_value}")
        ok = ru >= rs
        return Verdict(COMPLIES if ok else DEVIATES, f"{sub_value} rank {ru} vs required {spec_value} rank {rs}")

    if operator in ("equals_or_approved_equal", "standard"):
        if _norm_standard(sub_value) == _norm_standard(spec_value):
            return Verdict(COMPLIES, "exact standard")
        return Verdict(NEEDS_REVIEW, "different standard; 'or approved equal' requires engineer judgement")

    if operator in ("presence", "boolean"):
        return Verdict(COMPLIES, "present")

    return Verdict(NEEDS_REVIEW, f"unsupported operator '{operator}'")


def overall(verdicts: list[str], mandatory: list[bool] | None = None) -> str:
    """BR-30."""
    mandatory = mandatory or [True] * len(verdicts)
    if any(v in (DEVIATES, MISSING) and m for v, m in zip(verdicts, mandatory)):
        return "REVISE_AND_RESUBMIT"
    if any(v == NEEDS_REVIEW for v in verdicts):
        return "APPROVED_AS_NOTED"
    return "APPROVED"
