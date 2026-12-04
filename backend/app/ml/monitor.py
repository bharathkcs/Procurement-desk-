"""Model monitoring (spec 13.5): input drift (PSI), live gate checks on the last 50 labelled cases with
automatic deactivation, and the banners the UI shows for models that are off.

A "labelled case" is a dict holding what the model said and what really happened, for example a delivered order
`{"p10": 50, "p50": 60, "p90": 70, "actual": 66}`. Callers (a nightly job, the admin screen) pass recent cases;
nothing here reads production data on its own.
"""
from __future__ import annotations

import json
import logging
from typing import Callable

import numpy as np

from app.ml import registry

log = logging.getLogger("ml.monitor")
WINDOW = 50
PSI_WARN, PSI_ALERT = 0.1, 0.25


def psi(expected, actual, bins: int = 10) -> float:
    """Population Stability Index of `actual` against `expected`, quantile bins taken from `expected`."""
    e, a = np.asarray(expected, float), np.asarray(actual, float)
    e, a = e[~np.isnan(e)], a[~np.isnan(a)]
    if len(e) == 0 or len(a) == 0:
        return 0.0
    edges = np.unique(np.quantile(e, np.linspace(0, 1, bins + 1)))
    if len(edges) < 2:
        return 0.0 if np.allclose(a, e[0]) else float("inf")
    edges[0], edges[-1] = -np.inf, np.inf
    pe = np.histogram(e, edges)[0] / len(e)
    pa = np.histogram(a, edges)[0] / len(a)
    pe, pa = np.clip(pe, 1e-4, None), np.clip(pa, 1e-4, None)
    return float(np.sum((pa - pe) * np.log(pa / pe)))


def drift_level(value: float) -> str:
    return "alert" if value >= PSI_ALERT else "warn" if value >= PSI_WARN else "ok"


def feature_drift(train_frame, live_frame, columns: list[str]) -> dict[str, dict]:
    out = {}
    for c in columns:
        if c in train_frame and c in live_frame:
            v = psi(train_frame[c], live_frame[c])
            out[c] = {"psi": round(v, 4), "level": drift_level(v)}
    return out


# --------------------------------------------------------------------------------- live gate checks
def _lead_time(cases: list[dict]) -> dict[str, bool]:
    inside = np.mean([c["p10"] <= c["actual"] <= c["p90"] for c in cases])
    within = np.mean([abs(c["p50"] - c["actual"]) <= 0.2 * c["actual"] for c in cases])
    return {"coverage in [0.75,0.88]": bool(0.75 <= inside <= 0.88), "P50 within 20% >= 0.80": bool(within >= 0.80)}


def _binary(positive: str | int):
    def f(cases: list[dict]) -> dict[str, float]:
        tp = sum(c["predicted"] == positive and c["actual"] == positive for c in cases)
        fp = sum(c["predicted"] == positive and c["actual"] != positive for c in cases)
        fn = sum(c["predicted"] != positive and c["actual"] == positive for c in cases)
        return {"recall": tp / (tp + fn) if tp + fn else 1.0, "precision": tp / (tp + fp) if tp + fp else 1.0,
                "accuracy": float(np.mean([c["predicted"] == c["actual"] for c in cases]))}
    return f


def _vendor_risk(cases):
    m = _binary("HIGH_RISK")(cases)
    return {"HIGH_RISK recall >= 0.90": m["recall"] >= 0.90, "HIGH_RISK precision >= 0.80": m["precision"] >= 0.80,
            "accuracy >= 0.80": m["accuracy"] >= 0.80}


def _price_anomaly(cases):
    m = _binary(1)(cases)
    return {"recall >= 0.80": m["recall"] >= 0.80, "precision >= 0.70": m["precision"] >= 0.70}


def _item_matcher(cases):
    m = _binary(1)(cases)
    f1 = 2 * m["precision"] * m["recall"] / (m["precision"] + m["recall"]) if m["precision"] + m["recall"] else 0.0
    return {"F1 >= 0.90": f1 >= 0.90}


def _event_severity(cases):
    return {"within 1 >= 0.85": float(np.mean([abs(c["predicted"] - c["actual"]) <= 1 for c in cases])) >= 0.85}


def _clause(cases):
    labels = sorted({c["actual"] for c in cases} | {c["predicted"] for c in cases})
    f1s = []
    for lab in labels:
        m = _binary(lab)(cases)
        f1s.append(2 * m["precision"] * m["recall"] / (m["precision"] + m["recall"]) if m["precision"] + m["recall"] else 0.0)
    ex = _binary("EXCLUSION")(cases)["recall"]
    return {"macro-F1 >= 0.85": float(np.mean(f1s)) >= 0.85, "EXCLUSION recall >= 0.90": ex >= 0.90}


LIVE_GATES: dict[str, Callable[[list[dict]], dict[str, bool]]] = {
    "lead_time": _lead_time, "vendor_risk_rank": _vendor_risk, "price_anomaly": _price_anomaly,
    "item_matcher": _item_matcher, "event_severity": _event_severity, "clause_classifier": _clause}


def live_gates(name: str, cases: list[dict]) -> dict[str, bool]:
    return LIVE_GATES[name](cases[-WINDOW:])


def check_and_deactivate(name: str, cases: list[dict], min_cases: int = WINDOW) -> dict:
    """Score the last 50 labelled cases against the model's gate; deactivate the model when any gate fails.
    Fewer than `min_cases` cases: nothing is decided (too little evidence either way)."""
    recent = cases[-WINDOW:]
    if len(recent) < min_cases:
        return {"model": name, "checked": False, "n": len(recent), "reason": f"needs {min_cases} labelled cases"}
    gates = live_gates(name, recent)
    failed = [g for g, ok in gates.items() if not ok]
    out = {"model": name, "checked": True, "n": len(recent), "gates": gates, "deactivated": False}
    if failed:
        reason = f"Live check on the last {len(recent)} labelled cases failed: {', '.join(failed)}."
        card = registry.current_card(name) or {}
        if card.get("active"):
            registry.set_active(name, False, reason)
            out["deactivated"] = True
            log.warning("model %s deactivated: %s", name, reason)
        out["reason"] = reason
    return out


# --------------------------------------------------------------------------------- banners
def model_banners() -> list[dict]:
    """One banner per registered model that is not in use, with the reason in plain words."""
    out = []
    d = registry.models_dir()
    if not d.exists():
        return out
    for p in sorted(d.glob("*/model_card.json")):
        name = p.parent.name
        try:
            card = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            out.append({"model": name, "level": "error", "message": f"Model {name}: its card cannot be read."})
            continue
        if card.get("active") and card.get("passed_gate"):
            continue
        ver = card.get("version", "?")
        if card.get("deactivated_reason"):
            msg = f"Model {name} {ver} was switched off: {card['deactivated_reason']} The rules-based method is used instead."
        elif not card.get("passed_gate"):
            failed = [g for g, ok in (card.get("gates") or {}).items() if not ok]
            msg = f"Model {name} {ver} did not pass its quality gate ({', '.join(failed) or 'see model card'}) and is not used."
        else:
            msg = f"Model {name} {ver} is switched off by an administrator."
        out.append({"model": name, "version": ver, "level": "warning", "message": msg})
    return out
