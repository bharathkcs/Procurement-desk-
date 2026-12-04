"""Per-agent confidence calibration (spec 12.5 steps 2-4, 13.2 `calibrator_<agent>`).

`python -m app.ml.calibrate` collects (raw confidence, correct?) pairs per agent from the evaluation harness,
fits an isotonic regression per agent, measures Expected Calibration Error (10 equal-width bins) with 5-fold
cross-fitting (the calibrator is never scored on the cases it was fitted on), registers `calibrator_<agent>`
in the model registry and `ml_models` (active only when ECE <= 0.08), and writes reports/calibration.md.

Raw confidences come from the 12.5 formula (app/trust/confidence.raw_confidence) using the signals each agent
really has on that case; where an agent's evaluation set is all-correct the calibrator is "degenerate"
(constant) and the report says so instead of claiming a calibrated band.
"""
from __future__ import annotations

import json
import logging
import pickle
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression

from app.config import REPO_ROOT
from app.ml import registry
from app.ml.artifacts import ConstantCalibrator
from app.trust.confidence import raw_confidence

log = logging.getLogger("ml.calibrate")
DATA, SAMPLE = REPO_ROOT / "datasets", REPO_ROOT / "sample_docs"
ECE_TARGET = 0.08
BINS = 10
SEED = 42


# ------------------------------------------------------------------------------------------- metrics
def ece(p, y, bins: int = BINS) -> float:
    p, y = np.asarray(p, float), np.asarray(y, float)
    if len(p) == 0:
        return 0.0
    idx = np.minimum((p * bins).astype(int), bins - 1)
    return float(sum(abs(p[idx == b].mean() - y[idx == b].mean()) * (idx == b).mean() for b in range(bins) if (idx == b).any()))


def reliability(p, y, bins: int = BINS) -> list[dict]:
    p, y = np.asarray(p, float), np.asarray(y, float)
    idx = np.minimum((p * bins).astype(int), bins - 1)
    return [{"bin": f"{b / bins:.1f}-{(b + 1) / bins:.1f}", "n": int((idx == b).sum()), "mean_confidence": float(p[idx == b].mean()),
             "accuracy": float(y[idx == b].mean())} for b in range(bins) if (idx == b).any()]


def _iso():
    return IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)


def cross_fitted(p, y, k: int = 5) -> np.ndarray:
    p, y = np.asarray(p, float), np.asarray(y, int)
    folds = np.random.default_rng(SEED).permutation(len(p)) % k
    out = np.zeros(len(p))
    for f in range(k):
        tr = folds != f
        if not (~tr).any():
            continue
        if len(set(y[tr])) < 2:
            out[~tr] = y[tr].mean() if tr.any() else 0.5
        else:
            out[~tr] = _iso().fit(p[tr], y[tr]).predict(p[~tr])
    return out


@dataclass
class AgentCalibration:
    agent: str
    source: str
    raw: list[float] = field(default_factory=list)
    correct: list[int] = field(default_factory=list)
    error: str | None = None

    def fit(self) -> dict:
        if self.error or not self.raw:
            return {"agent": self.agent, "source": self.source, "n": 0, "status": "not collected", "error": self.error, "passed_gate": False}
        p, y = np.asarray(self.raw, float), np.asarray(self.correct, int)
        out = {"agent": self.agent, "source": self.source, "n": int(len(p)), "accuracy": float(y.mean()), "mean_raw_confidence": float(p.mean()),
               "ece_raw": ece(p, y), "reliability_raw": reliability(p, y)}
        if len(set(y)) < 2:
            cal = ConstantCalibrator(y.mean())
            out |= {"status": "degenerate (single outcome on the evaluation set)", "calibrator": "constant", "ece_calibrated": 0.0,
                    "reliability_calibrated": reliability(cal.predict(p), y), "passed_gate": True,
                    "note": f"Every evaluation case was {'correct' if y.mean() == 1 else 'wrong'}; the calibrator returns {y.mean():.2f}. "
                            "This says nothing about harder real inputs."}
        else:
            cv = cross_fitted(p, y)
            cal = _iso().fit(p, y)
            ec = ece(cv, y)
            out |= {"status": "calibrated" if ec <= ECE_TARGET else "FLAGGED: calibrated ECE above target, raw confidence shown",
                    "calibrator": "isotonic", "ece_calibrated": ec, "reliability_calibrated": reliability(cv, y), "passed_gate": ec <= ECE_TARGET}
            levels = np.unique(np.round(cal.predict(np.unique(p)), 4))
            if len(levels) < 2:                                     # ECE of a constant is trivially small: say so
                out["status"] += " (constant: raw confidence does not separate right from wrong here)"
                out["note"] = (f"The fitted calibrator returns {levels[0]:.2f} for every input: on this set the raw confidence "
                               f"{'takes a single value' if len(np.unique(p)) == 1 else 'does not rank correct above wrong answers'}, "
                               "so the low ECE only means the average is right.")
        out["_model"] = cal
        return out


# ------------------------------------------------------------------------------------------- collectors
def _a1() -> AgentCalibration:
    from app.agents.a1_intake.email_match import match_email
    c = AgentCalibration("A1", "datasets/holdout/intake_emails_SYNTHETIC.json (20 emails)")
    em = json.loads((DATA / "holdout/intake_emails_SYNTHETIC.json").read_text())
    pk = {code: {} for code in em["open_packages"]}
    for e in em["emails"]:
        m = match_email(e["sender"], e["subject"], e["body"], e["has_attachments"], pk, em["invites"], llm_classifier=None)
        got = m.package_code if m.status == "matched" else m.status
        c.raw.append(raw_confidence(evidence=float(m.confidence or 0.0), method="rules"))
        c.correct.append(int(got == e["expected"]))
    return c


def _a2() -> AgentCalibration:
    from app.rules.vendor_rules import vendor_label
    c = AgentCalibration("A2", "datasets/vendor_risk/vendors.csv (600 vendors, BR-10 rule label)")
    vr = pd.read_csv(DATA / "vendor_risk/vendors.csv")
    for r in vr.to_dict("records"):
        c.raw.append(raw_confidence(method="rules", completeness=max(r["checks_completed_pct"], 0) / 100))
        c.correct.append(int(vendor_label(r)[0] == r["label"]))
    return c


def _a3() -> AgentCalibration:
    from app.rules.leveling_rules import classify_clause
    c = AgentCalibration("A3", "clause classification: clauses.csv test split + both re-worded hold-outs")
    _, card = None, None
    vdir = registry.models_dir() / "clause_classifier"
    lr = None
    if (vdir / "model.pkl").exists():
        with open(vdir / "model.pkl", "rb") as fh:                  # used as an agreement signal even though it failed its own gate
            lr = pickle.load(fh)
    frames = [pd.read_csv(DATA / "bid_clauses/clauses.csv").query("split == 'test'")[["text", "clause_type"]]]
    frames += [pd.read_csv(DATA / "holdout" / f)[["text", "clause_type"]] for f in ("clauses_reworded_SYNTHETIC.csv", "clauses_reworded_B_SYNTHETIC.csv")]
    df = pd.concat(frames, ignore_index=True)
    rule = [classify_clause(t).clause_type for t in df.text]
    if lr is not None:
        proba = lr.predict_proba(df.text)
        pred = lr.classes_[proba.argmax(1)]
        for r, lp, pm, truth in zip(rule, pred, proba.max(1), df.clause_type):
            c.raw.append(raw_confidence(agreement=float(r == lp), evidence=float(pm), method="rules"))
            c.correct.append(int(r == truth))
    else:
        for r, truth in zip(rule, df.clause_type):
            c.raw.append(raw_confidence(method="rules"))
            c.correct.append(int(r == truth))
    return c


def _a4() -> AgentCalibration:
    from app.rules.submittal_rules import decide
    c = AgentCalibration("A4", "datasets/submittal_compliance/requirement_checks.csv (360 cases)")
    df = pd.read_csv(DATA / "submittal_compliance/requirement_checks.csv")
    n = lambda v: None if pd.isna(v) else v  # noqa: E731
    for r in df.itertuples():
        v = decide(r.operator, n(r.spec_value), n(r.spec_unit), n(r.submittal_value), n(r.submittal_unit))
        c.raw.append(raw_confidence(method="rules", completeness=0.5 if n(r.submittal_value) is None else 1.0))
        c.correct.append(int(v.verdict == r.expected_verdict))
    return c


def _a5() -> AgentCalibration:
    """A5 confidence rule (A5 step 6) per test order vs 'actual inside P10-P90'."""
    c = AgentCalibration("A5", "lead_time_history.csv test split: actual delivery inside the P10-P90 range")
    model, card = registry.load_model("lead_time")
    if model is None:
        c.error = "lead_time model not active"
        return c
    te = pd.read_csv(DATA / "lead_time/lead_time_history.csv").query("split == 'test'")
    qp = model.predict_quantiles(te)
    quote, act = te.vendor_quoted_weeks.values, te.actual_lead_time_weeks.values
    p10, p50, p90 = quote * np.exp(qp[0.1] - model.qhat), quote * np.exp(qp[0.5]), quote * np.exp(qp[0.9] + model.qhat)
    counts = card.get("category_counts", {})
    for i, cat in enumerate(te.category):
        conf = 0.85 if (p90[i] / p50[i] <= 1.35 and counts.get(cat, 0) >= 30) else 0.7
        c.raw.append(conf)
        c.correct.append(int(p10[i] <= act[i] <= p90[i]))
    return c


def _a6() -> AgentCalibration:
    from app.agents.a6_global_watch.agent import RUBRIC, classify, match_location
    c = AgentCalibration("A6", "event severity within +/-1: dataset test split + both re-worded hold-outs")
    vdir = registry.models_dir() / "event_severity"
    tf = None
    if (vdir / "model.pkl").exists():
        with open(vdir / "model.pkl", "rb") as fh:                  # agreement signal only
            tf = pickle.load(fh)
    frames = [pd.read_csv(DATA / "news_severity/events_SYNTHETIC_NOT_REAL_NEWS.csv").query("split == 'test'")]
    frames += [pd.read_csv(DATA / "holdout" / f) for f in ("news_reworded_SYNTHETIC.csv", "news_reworded_B_SYNTHETIC.csv")]
    df = pd.concat([f[["headline", "summary", "location", "severity"]] for f in frames], ignore_index=True)
    texts = (df.headline + " . " + df.summary).tolist()
    ml = tf.predict(texts) if tf is not None else None
    mp = tf.predict_proba(texts).max(1) if tf is not None else None

    def sev_of(cat):
        r = RUBRIC[cat]
        return r[0] if isinstance(r, (tuple, list)) else r["severity"]
    for i, (h, s, loc, truth) in enumerate(zip(df.headline, df.summary, df.location, df.severity)):
        sev = sev_of(classify(f"{h}. {s}", (match_location(f"{h}. {s} {loc}") or {}).get("kind"))[0])
        if ml is not None:
            c.raw.append(raw_confidence(agreement=float(abs(int(ml[i]) - sev) <= 1), evidence=float(mp[i]), method="rules"))
        else:
            c.raw.append(raw_confidence(method="rules"))
        c.correct.append(int(abs(sev - truth) <= 1))
    return c


def _ask() -> AgentCalibration:
    from app.rag.ask import ask
    from app.rag.demo_index import build
    c = AgentCalibration("ASK", "datasets/holdout/ask_questions.csv (30 questions)")
    idx, _ = build()
    aq = pd.read_csv(DATA / "holdout/ask_questions.csv")
    for r in aq.itertuples():
        o = ask(idx, r.question)
        ret = (o.get("grounding_report") or {}).get("retrieved") or []
        top = max([x.get("rerank", 0.0) for x in ret] or [0.0])
        srcs = o.get("sources") or []
        cit = (sum(bool(s.get("verified")) for s in srcs) / len(srcs)) if srcs else None
        c.raw.append(raw_confidence(evidence=min(1.0, float(top)), citations=cit, method="rules"))
        ok = bool(o["abstain"]) if r.expected == "ABSTAIN" else ((not o["abstain"]) and r.expected in o["answer"])
        c.correct.append(int(ok))
    return c


COLLECTORS = {"A1": _a1, "A2": _a2, "A3": _a3, "A4": _a4, "A5": _a5, "A6": _a6, "ASK": _ask}


def agent_code(agent: str) -> str:
    a = agent.upper()
    return "ASK" if a.startswith("ASK") else a[:2]


def load_calibrator(agent: str):
    """The active calibrator for an agent ("A3" or "A3_bid_leveling"), or None (raw confidence is then used)."""
    model, _ = registry.load_model(f"calibrator_{agent_code(agent)}")
    return model


def run(agents: list[str] | None = None, write_report: bool = True) -> list[dict]:
    results = []
    for code in agents or list(COLLECTORS):
        try:
            ac = COLLECTORS[code]()
        except Exception as e:                                     # a broken collector is reported, never hidden
            log.exception("calibration collector %s failed", code)
            ac = AgentCalibration(code, "-", error=f"{type(e).__name__}: {e}")
        res = ac.fit()
        cal = res.pop("_model", None)
        if cal is not None:
            card = {"task": f"calibrate {code} confidence to P(correct)", "algorithm": res.get("calibrator"),
                    "metrics": {k: res[k] for k in ("n", "accuracy", "mean_raw_confidence", "ece_raw", "ece_calibrated") if k in res},
                    "gates": {f"ECE <= {ECE_TARGET}": bool(res["passed_gate"])}, "passed_gate": bool(res["passed_gate"]),
                    "data_hash": None, "features": ["raw_confidence"], "baseline": "uncalibrated raw confidence",
                    "limitations": res.get("note") or f"Fitted on {res['n']} synthetic evaluation cases ({res['source']})."}
            registry.save(f"calibrator_{code}", "1.0.0", cal, card, make_current=True)
        results.append(res)
    if write_report:
        write_calibration_report(results)
    return results


def write_calibration_report(results: list[dict], path: Path | None = None) -> Path:
    path = path or REPO_ROOT / "reports" / "calibration.md"
    out = ["# Confidence calibration", "",
           "Generated by `python -m app.ml.calibrate` (also run by `make eval`). Spec 12.5: raw confidence is the weighted",
           "signal mean from app/trust/confidence.py; an isotonic regression per agent maps it to the observed share correct.",
           f"ECE uses {BINS} equal-width bins; the calibrated ECE is cross-fitted (5 folds) so no case scores its own fit. Target: ECE <= {ECE_TARGET}.",
           "All evaluation data is synthetic, and several sets are small: treat these numbers as a check of the mechanism, not of real accuracy.", "",
           "| Agent | Cases | Accuracy | Mean raw conf. | ECE raw | ECE calibrated | Status |", "|---|---|---|---|---|---|---|"]
    for r in results:
        if r.get("n", 0) == 0:
            out.append(f"| {r['agent']} | 0 | - | - | - | - | NOT COLLECTED: {r.get('error')} |")
            continue
        out.append(f"| {r['agent']} | {r['n']} | {r['accuracy']:.3f} | {r['mean_raw_confidence']:.3f} | {r['ece_raw']:.3f} | "
                   f"{r['ece_calibrated']:.3f} | {r['status']} |")
    for r in results:
        if r.get("n", 0) == 0:
            continue
        out += ["", f"## {r['agent']}: {r['source']}", ""]
        if r.get("note"):
            out += [r["note"], ""]
        out += ["Reliability (raw)", "", "| Bin | n | Mean confidence | Accuracy |", "|---|---|---|---|"]
        out += [f"| {b['bin']} | {b['n']} | {b['mean_confidence']:.3f} | {b['accuracy']:.3f} |" for b in r["reliability_raw"]]
        out += ["", "Reliability (calibrated, cross-fitted)", "", "| Bin | n | Mean confidence | Accuracy |", "|---|---|---|---|"]
        out += [f"| {b['bin']} | {b['n']} | {b['mean_confidence']:.3f} | {b['accuracy']:.3f} |" for b in r["reliability_calibrated"]]
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path


if __name__ == "__main__":
    res = run(sys.argv[1:] or None)
    for r in res:
        print(f"{r['agent']}: n={r.get('n')} ece_raw={r.get('ece_raw', float('nan')):.3f} ece_cal={r.get('ece_calibrated') if r.get('ece_calibrated') is not None else float('nan'):.3f} {r.get('status')}")
