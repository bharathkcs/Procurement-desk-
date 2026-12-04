"""Loud dataset schema checks before training (spec 13.3 step 1).

pandera is not an approved dependency here, so this module does the same job: required columns, no NaN in
targets, closed category sets, value ranges and the split column. All problems are collected and raised
together so a bad file fails with one readable message."""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

SPLITS = {"train", "val", "test"}


class DatasetError(ValueError):
    pass


@dataclass
class Schema:
    required: list[str]
    target: str
    categories: dict[str, set] = field(default_factory=dict)       # column -> allowed values
    ranges: dict[str, tuple[float | None, float | None]] = field(default_factory=dict)
    nonempty_text: list[str] = field(default_factory=list)
    needs_split: bool = True


SCHEMAS: dict[str, Schema] = {
    "lead_time": Schema(
        required=["category", "rating_class", "manufacturer_region", "customization", "order_quarter", "quantity",
                  "market_tightness_index", "tariff_exposure", "expedite_requested", "vendor_on_time_rate",
                  "vendor_quoted_weeks", "actual_lead_time_weeks", "split"],
        target="actual_lead_time_weeks",
        categories={"customization": {"standard", "configured", "custom"}, "tariff_exposure": {0, 1}, "expedite_requested": {0, 1}},
        ranges={"vendor_quoted_weeks": (0.5, 400), "actual_lead_time_weeks": (0.5, 500), "vendor_on_time_rate": (0, 1),
                "market_tightness_index": (0, 5), "quantity": (1, None)}),
    "vendor_risk_rank": Schema(
        required=["gst_status", "company_status", "email_domain_type", "address_type", "company_age_months", "domain_age_days",
                  "checks_completed_pct", "price_deviation_pct", "label", "split"],
        target="label", categories={"label": {"VERIFIED", "HIGH_RISK", "UNVERIFIED"}},
        # -1 is the dataset's sentinel for "not available" (no registration / no website)
        ranges={"checks_completed_pct": (0, 100), "company_age_months": (-1, None), "domain_age_days": (-1, None)}),
    "event_severity": Schema(required=["headline", "summary", "severity", "should_alert", "split"], target="severity",
                             categories={"should_alert": {0, 1}}, ranges={"severity": (1, 10)}, nonempty_text=["headline"]),
    "item_matcher": Schema(required=["name_a", "name_b", "is_match", "split"], target="is_match", categories={"is_match": {0, 1}},
                           nonempty_text=["name_a", "name_b"]),
    "price_anomaly": Schema(required=["line_id", "package_id", "vendor", "scope_item", "spec_quantity", "quoted_quantity",
                                      "unit_price_inr", "is_anomaly", "split"], target="is_anomaly",
                            categories={"is_anomaly": {0, 1}}, ranges={"unit_price_inr": (0, None), "quoted_quantity": (0, None)}),
    "clause_classifier": Schema(required=["text", "clause_type", "split"], target="clause_type",
                                categories={"clause_type": {"INCLUSION", "EXCLUSION", "CONDITION", "NEUTRAL"}}, nonempty_text=["text"]),
    "clause_holdout": Schema(required=["text", "clause_type"], target="clause_type",
                             categories={"clause_type": {"INCLUSION", "EXCLUSION", "CONDITION", "NEUTRAL"}}, nonempty_text=["text"],
                             needs_split=False),
}


def check(df: pd.DataFrame, schema: Schema | str, source: str = "dataset") -> pd.DataFrame:
    s = SCHEMAS[schema] if isinstance(schema, str) else schema
    problems: list[str] = []
    missing = [c for c in s.required if c not in df.columns]
    if missing:
        raise DatasetError(f"{source}: missing columns {missing}")
    if df.empty:
        problems.append("no rows")
    if df[s.target].isna().any():
        problems.append(f"{int(df[s.target].isna().sum())} NaN value(s) in target '{s.target}'")
    if s.needs_split:
        bad = set(df["split"].dropna().unique()) - SPLITS
        if bad or df["split"].isna().any():
            problems.append(f"split must be train/val/test (found {sorted(map(str, bad)) or 'NaN'})")
        for sp in SPLITS:
            if not (df["split"] == sp).any():
                problems.append(f"split '{sp}' has no rows")
    for col, allowed in s.categories.items():
        if col in df.columns:
            unknown = set(df[col].dropna().unique()) - allowed
            if unknown:
                problems.append(f"unknown categories in '{col}': {sorted(map(str, unknown))[:5]}")
    for col, (lo, hi) in s.ranges.items():
        if col in df.columns:
            v = pd.to_numeric(df[col], errors="coerce")
            if v.isna().any() and col == s.target:
                problems.append(f"non-numeric values in '{col}'")
            if lo is not None and (v < lo).any():
                problems.append(f"'{col}' below {lo} in {int((v < lo).sum())} row(s)")
            if hi is not None and (v > hi).any():
                problems.append(f"'{col}' above {hi} in {int((v > hi).sum())} row(s)")
    for col in s.nonempty_text:
        if col in df.columns and (df[col].isna() | (df[col].astype(str).str.strip() == "")).any():
            problems.append(f"empty text in '{col}'")
    if problems:
        raise DatasetError(f"{source}: " + "; ".join(problems))
    return df
