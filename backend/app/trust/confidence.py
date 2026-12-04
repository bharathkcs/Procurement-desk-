"""Confidence (spec 12.5).

Raw confidence = weighted mean of the available signals (each 0-1):
  extraction agreement across self-consistency runs   0.30
  citation verification ratio                          0.25
  retrieval / evidence strength                        0.15
  method reliability (rules 1.0, ML gate-passed 0.9, LLM-only 0.7)  0.20
  input completeness                                   0.10
Signals that do not apply to an output are left out and the weights renormalise.

Calibration maps raw confidence to observed correctness per agent with isotonic regression fitted on the
evaluation harness (app/ml/calibrate.py, stored in ml_models as calibrator_<agent>). Uncalibrated agents
use the raw value and are flagged in reports/calibration.md.
"""
from __future__ import annotations

from functools import lru_cache

WEIGHTS = {"agreement": 0.30, "citations": 0.25, "evidence": 0.15, "method": 0.20, "completeness": 0.10}
METHOD_RELIABILITY = {"rules": 1.0, "ml": 0.9, "llm": 0.7, "estimate": 0.6}


def raw_confidence(agreement: float | None = None, citations: float | None = None, evidence: float | None = None,
                   method: str | float | None = None, completeness: float | None = None) -> float:
    m = METHOD_RELIABILITY.get(method, None) if isinstance(method, str) else method
    sig = {"agreement": agreement, "citations": citations, "evidence": evidence, "method": m, "completeness": completeness}
    used = {k: max(0.0, min(1.0, float(v))) for k, v in sig.items() if v is not None}
    if not used:
        return 0.0
    w = sum(WEIGHTS[k] for k in used)
    return round(sum(WEIGHTS[k] * v for k, v in used.items()) / w, 4)


@lru_cache(maxsize=16)
def _calibrator(agent: str):
    try:
        from app.ml.calibrate import load_calibrator
        return load_calibrator(agent)
    except Exception:
        return None


def calibrated(agent: str, raw: float) -> tuple[float, bool]:
    """Returns (confidence, calibrated?)."""
    cal = _calibrator(agent)
    if cal is None:
        return raw, False
    try:
        return round(float(cal.predict([raw])[0]), 4), True
    except Exception:
        return raw, False


def reset() -> None:
    _calibrator.cache_clear()
