"""`python -m app.ml.train <model|all>` (spec 13.3).

1. Load the CSV and validate it loudly (app/ml/validate.py; pandera equivalent).
2. Split by the `split` column. Never tune on `test`.
3. Train with a fixed seed; tune hyper-parameters on `val` only (small grids).
4. Calibrate (CQR for lead_time; isotonic/sigmoid chosen by CV on val for classifiers).
5. Evaluate on `test`: gate metrics (13.4) and the baseline comparison.
6. Write models/<name>/<version>/ + model_card.json and upsert `ml_models` (app/ml/registry.py). A version is
   active only if it passed its gate; agents fall back to rules/priors otherwise (13.1, BR-70)."""
from __future__ import annotations

import difflib
import itertools
import json
import re
import sys

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import GradientBoostingClassifier, GradientBoostingRegressor, IsolationForest
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score, precision_score, recall_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder

from app.config import REPO_ROOT
from app.ml import registry, validate
from app.ml.artifacts import LightGBMTabular, RuleModel, SigmoidCalibrator as _Sigmoid
from app.ml.lead_time_model import LT_CAT, LT_NUM, LightGBMLeadTime, SklearnLeadTime

DATA = REPO_ROOT / "datasets"
MODELS = REPO_ROOT / "models"            # default registry dir (MODEL_REGISTRY_DIR overrides; see registry.models_dir())
SEED = 42

__all__ = ["MODELS", "TRAINERS", "LT_CAT", "LT_NUM", "load_model", "match_features", "calibrated", "ece", "calibrate"]


def _load(name: str, rel: str) -> tuple[pd.DataFrame, str]:
    path = DATA / rel
    df = validate.check(pd.read_csv(path), name, rel)
    return df, registry.file_hash(path)


def _splits(df):
    return (df[df.split == s] for s in ("train", "val", "test"))


def ece(p, y, bins: int = 10) -> float:
    """Expected calibration error with equal-width bins."""
    p, y = np.asarray(p, float), np.asarray(y, float)
    if len(p) == 0:
        return 0.0
    idx = np.minimum((p * bins).astype(int), bins - 1)
    return float(sum(abs(p[idx == b].mean() - y[idx == b].mean()) * (idx == b).mean() for b in range(bins) if (idx == b).any()))


def _cv_ece(make, p, y, k=5) -> float:
    rng = np.random.default_rng(SEED)
    folds = rng.permutation(len(p)) % k
    out = np.zeros(len(p))
    for f in range(k):
        tr = folds != f
        if len(set(np.asarray(y)[tr])) < 2:
            return 1.0
        out[~tr] = make().fit(np.asarray(p)[tr], np.asarray(y)[tr]).predict(np.asarray(p)[~tr])
    return ece(out, y)


def calibrate(p_val, y_val, p_test, y_test):
    """Calibrator chosen by 5-fold CV on val only (isotonic vs sigmoid), refit on all of val (spec 13.3 step 4).
    Gate: ECE <= 0.08 on test (13.4). A calibrator that fails is not used; confidence is then shown uncalibrated."""
    makers = {"isotonic": lambda: IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0), "sigmoid": _Sigmoid}
    y_val = np.asarray(y_val).astype(int)
    if len(set(y_val)) < 2:                                       # degenerate val labels (all correct): nothing to learn
        return None, {"ece_raw": ece(p_test, y_test), "ece_calibrated": None, "calibrator": "none (single-class val)"}, {}
    choice = min(makers, key=lambda k: _cv_ece(makers[k], p_val, y_val))
    cal = makers[choice]().fit(p_val, y_val)
    m = {"ece_raw": ece(p_test, y_test), "ece_calibrated": ece(cal.predict(p_test), y_test), "calibrator": choice}
    ok = m["ece_calibrated"] <= 0.08
    m["calibrator_passed_gate"] = ok
    return (cal if ok else None), m, {}


def _choose_current(name: str, cards: list[dict]) -> dict:
    """Make the highest passing version current; if none passed, the newest (inactive) one."""
    passing = [c for c in cards if c["passed_gate"]]
    pick = max(passing or cards, key=lambda c: registry._vkey(c["version"]))
    registry.set_current(name, pick["version"])
    return registry.current_card(name)


# ------------------------------------------------------------------ lead time
def _lt_target(d: pd.DataFrame) -> np.ndarray:
    return np.log(d.actual_lead_time_weeks.values / d.vendor_quoted_weeks.values)


def _pinball(y, yp, q) -> float:
    e = y - yp
    return float(np.mean(np.maximum(q * e, (q - 1) * e)))


def _lt_metrics(model, te: pd.DataFrame) -> dict:
    qp = model.predict_quantiles(te)
    quote, act = te.vendor_quoted_weeks.values, te.actual_lead_time_weeks.values
    p10, p50, p90 = quote * np.exp(qp[0.1] - model.qhat), quote * np.exp(qp[0.5]), quote * np.exp(qp[0.9] + model.qhat)
    return {"coverage_p10_p90": float(np.mean((act >= p10) & (act <= p90))),
            "p50_within_20pct": float(np.mean(np.abs(p50 - act) / act <= 0.20)),
            "mae_weeks": float(np.mean(np.abs(p50 - act))), "mae_quote_weeks": float(np.mean(np.abs(quote - act))),
            "median_bias": float(np.median((p50 - act) / act)), "quote_median_bias": float(np.median((quote - act) / act)),
            "quote_within_20pct": float(np.mean(np.abs(quote - act) / act <= 0.20)), "n_test": int(len(te))}


def _lt_gates(m: dict) -> dict:
    return {"coverage in [0.75,0.88]": 0.75 <= m["coverage_p10_p90"] <= 0.88, "P50 within 20% >= 0.80": m["p50_within_20pct"] >= 0.80,
            "MAE beats vendor quote": m["mae_weeks"] < m["mae_quote_weeks"], "|median bias| <= 0.03": abs(m["median_bias"]) <= 0.03}


def _cqr_qhat(lo, hi, y) -> float:
    scores = np.maximum(lo - y, y - hi)
    n = len(scores)
    return float(np.quantile(scores, min(1.0, np.ceil((n + 1) * 0.80) / n)))


def _train_lt_sklearn(tr, va):
    models = {}
    for q in (0.1, 0.5, 0.9):
        pre = ColumnTransformer([("c", OneHotEncoder(handle_unknown="ignore"), LT_CAT), ("n", "passthrough", LT_NUM)])
        models[q] = Pipeline([("p", pre), ("g", GradientBoostingRegressor(loss="quantile", alpha=q, n_estimators=300, max_depth=2,
                                                                          learning_rate=0.05, random_state=0))]).fit(tr, _lt_target(tr))
    qhat = _cqr_qhat(models[0.1].predict(va), models[0.9].predict(va), _lt_target(va))
    return SklearnLeadTime(models, qhat, tr.category.value_counts().to_dict())


LGBM_LT_GRID = list(itertools.product([7, 15], [0.03, 0.06], [200, 500], [20, 40]))   # num_leaves, learning_rate, n_estimators, min_child_samples


def _train_lt_lightgbm(tr, va):
    import lightgbm as lgb
    cats = {c: sorted(tr[c].astype(str).unique()) for c in LT_CAT}
    shell = LightGBMLeadTime({}, cats, 0.0, {}, {})
    Xtr, Xva, ytr, yva = shell.frame(tr), shell.frame(va), _lt_target(tr), _lt_target(va)
    models, params, val_loss = {}, {}, {}
    for q in (0.1, 0.5, 0.9):
        best = None
        for nl, lr, ne, mc in LGBM_LT_GRID:                  # tuned on val only (13.3 step 3)
            m = lgb.LGBMRegressor(objective="quantile", alpha=q, num_leaves=nl, learning_rate=lr, n_estimators=ne, min_child_samples=mc,
                                  random_state=SEED, deterministic=True, force_col_wise=True, verbose=-1)
            m.fit(Xtr, ytr)
            s = _pinball(yva, m.predict(Xva), q)
            if best is None or s < best[0]:
                best = (s, m, {"num_leaves": nl, "learning_rate": lr, "n_estimators": ne, "min_child_samples": mc})
        val_loss[q], models[q], params[str(q)] = best[0], best[1], best[2]
    qhat = _cqr_qhat(models[0.1].predict(Xva), models[0.9].predict(Xva), yva)
    return LightGBMLeadTime(models, cats, qhat, tr.category.value_counts().to_dict(), {"chosen": params, "val_pinball": val_loss})


def train_lead_time() -> dict:
    df, h = _load("lead_time", "lead_time/lead_time_history.csv")
    tr, va, te = _splits(df)
    base = {"task": "delivery range (P10/P50/P90 of log(actual/quote), CQR-widened)", "data_hash": h, "features": LT_CAT + LT_NUM,
            "baseline": "trust the vendor quote"}
    cards = []
    sk = _train_lt_sklearn(tr, va)
    m = _lt_metrics(sk, te)
    g = _lt_gates(m)
    cards.append(registry.save("lead_time", "1.0.0", sk, {**base, "algorithm": "sklearn GradientBoostingRegressor (quantile) + CQR",
                                                          "metrics": m, "gates": g, "passed_gate": all(g.values()), "qhat": sk.qhat,
                                                          "category_counts": sk.category_counts,
                                                          "limitations": "Superseded by 2.0.0 when that passes its gate. Synthetic history."},
                               make_current=False))
    lg = _train_lt_lightgbm(tr, va)
    m = _lt_metrics(lg, te)
    g = _lt_gates(m)
    boosters = {f"model_q{int(q * 100):02d}.txt": mdl.booster_.model_to_string() for q, mdl in lg.models.items()}
    lim = ("Synthetic history. Does not beat a good vendor quote on +/-20% alone (P50 within 20%: model "
           f"{m['p50_within_20pct']:.3f} vs quote {m['quote_within_20pct']:.3f}); its value is de-biasing, a lower average error and a "
           "calibrated range. Hyper-parameters and the CQR margin both use the val split.")
    if all(g.values()) and m["p50_within_20pct"] < 0.81:
        lim += f" The P50-within-20% gate passes at its boundary ({m['p50_within_20pct']:.3f} vs 0.80)."
    cards.append(registry.save("lead_time", "2.0.0", lg, {**base, "algorithm": "LightGBM quantile regression (alpha 0.1/0.5/0.9) + CQR",
                                                          "metrics": m, "gates": g, "passed_gate": all(g.values()), "qhat": lg.qhat,
                                                          "hyperparameters": lg.params, "category_counts": lg.category_counts,
                                                          "drivers": "SHAP values (pred_contrib) on the P50 model", "limitations": lim},
                               extra_files=boosters, make_current=False))
    if not cards[1]["passed_gate"] and cards[0]["passed_gate"]:
        c = registry.version_card("lead_time", "1.0.0")
        c["limitations"] = "Kept current because LightGBM 2.0.0 failed its gate: " + ", ".join(k for k, v in cards[1]["gates"].items() if not v)
        (registry.models_dir() / "lead_time" / "1.0.0" / "model_card.json").write_text(json.dumps(c, indent=2, default=float))
    return _choose_current("lead_time", cards)


# ------------------------------------------------------------------ vendor risk
VR_CAT = ["gst_status", "company_status", "email_domain_type", "address_type"]
VR_NUM = ["company_age_months", "domain_age_days", "references_verified", "checks_completed_pct", "price_deviation_pct",
          "pdf_metadata_edited", "on_debarment_list", "fraud_court_cases", "bank_name_mismatch", "certificates_claimed",
          "certificates_checked", "certificates_verified"]


def _vr_metrics(model, te) -> dict:
    pr = model.predict(te)
    return {"high_risk_recall": float(recall_score(te.label, pr, labels=["HIGH_RISK"], average="macro")),
            "high_risk_precision": float(precision_score(te.label, pr, labels=["HIGH_RISK"], average="macro", zero_division=0)),
            "accuracy": float(np.mean(te.label.values == pr))}


def _vr_gates(met) -> dict:
    return {"HIGH_RISK recall >= 0.90": met["high_risk_recall"] >= 0.90, "HIGH_RISK precision >= 0.80": met["high_risk_precision"] >= 0.80,
            "accuracy >= 0.80": met["accuracy"] >= 0.80}


def _vr_calibrate(model, va, te):
    hi = list(model.classes_).index("HIGH_RISK")
    return calibrate(model.predict_proba(va)[:, hi], (va.label == "HIGH_RISK").values, model.predict_proba(te)[:, hi],
                     (te.label == "HIGH_RISK").values)


def train_vendor_risk() -> dict:
    import lightgbm as lgb
    df, h = _load("vendor_risk_rank", "vendor_risk/vendors.csv")
    tr, va, te = _splits(df)
    base = {"task": "order vendors within a rule label (P(HIGH_RISK))", "data_hash": h, "features": VR_CAT + VR_NUM,
            "baseline": "rule label only, no ordering", "limitations": "Ranking only; the label always comes from rule BR-10. Synthetic vendors."}
    cards = []
    pre = ColumnTransformer([("c", OneHotEncoder(handle_unknown="ignore"), VR_CAT), ("n", "passthrough", VR_NUM)])
    sk = Pipeline([("p", pre), ("g", GradientBoostingClassifier(random_state=0, n_estimators=300, max_depth=3))]).fit(tr, tr.label)
    iso, cm, _ = _vr_calibrate(sk, va, te)
    sk.calibrator_ = iso
    met = _vr_metrics(sk, te)
    g = _vr_gates(met)
    cards.append(registry.save("vendor_risk_rank", "1.0.0", sk, {**base, "algorithm": "sklearn GradientBoostingClassifier",
                                                                 "metrics": {**met, **cm}, "gates": g, "passed_gate": all(g.values())},
                               make_current=False))
    cats = {c: sorted(tr[c].astype(str).unique()) for c in VR_CAT}
    best = None
    for nl, ne, lr in itertools.product([7, 15], [100, 300], [0.05, 0.1]):       # tuned on val accuracy only
        clf = lgb.LGBMClassifier(num_leaves=nl, n_estimators=ne, learning_rate=lr, min_child_samples=10, random_state=SEED,
                                 deterministic=True, force_col_wise=True, verbose=-1)
        w = LightGBMTabular(clf, VR_CAT, VR_NUM, cats).fit(tr, tr.label)
        acc = float(np.mean(w.predict(va) == va.label.values))
        if best is None or acc > best[0]:
            best = (acc, w, {"num_leaves": nl, "n_estimators": ne, "learning_rate": lr})
    lw = best[1]
    iso, cm, _ = _vr_calibrate(lw, va, te)
    lw.calibrator_ = iso
    met = _vr_metrics(lw, te)
    g = _vr_gates(met)
    cards.append(registry.save("vendor_risk_rank", "2.0.0", lw, {**base, "algorithm": "LightGBM classifier", "hyperparameters": best[2],
                                                                 "metrics": {**met, **cm, "val_accuracy": best[0]}, "gates": g,
                                                                 "passed_gate": all(g.values())}, make_current=False))
    return _choose_current("vendor_risk_rank", cards)


# ------------------------------------------------------------------ event severity
def train_event_severity() -> dict:
    df, h = _load("event_severity", "news_severity/events_SYNTHETIC_NOT_REAL_NEWS.csv")
    df["text"] = df.headline + " . " + df.summary
    tr, va, te = _splits(df)
    m = Pipeline([("t", TfidfVectorizer(ngram_range=(1, 2))), ("l", LogisticRegression(max_iter=2000, C=5))]).fit(tr.text, tr.severity)
    pr = m.predict(te.text)
    conf = lambda x: m.predict_proba(x.text).max(axis=1)  # noqa: E731
    iso, cm, _ = calibrate(conf(va), (m.predict(va.text) == va.severity.values), conf(te), (pr == te.severity.values))
    m.calibrator_ = iso
    met = {"within_1": float(np.mean(np.abs(pr - te.severity.values) <= 1)), "exact": float(np.mean(pr == te.severity.values)),
           "alert_recall": float(recall_score(te.should_alert, (pr >= 8).astype(int)))}
    # the spec measures this gate on a re-worded hold-out (13.4): report it, gate on it
    for tag, f in (("reworded_A", "news_reworded_SYNTHETIC.csv"), ("reworded_B", "news_reworded_B_SYNTHETIC.csv")):
        p = DATA / "holdout" / f
        if p.exists():
            hd = pd.read_csv(p)
            hp = m.predict((hd.headline + " . " + hd.summary))
            met[f"within_1_{tag}"] = float(np.mean(np.abs(hp - hd.severity.values) <= 1))
            met[f"alert_recall_{tag}"] = float(recall_score(hd.should_alert, (hp >= 8).astype(int)))
    hold_w1 = min(v for k, v in met.items() if k.startswith("within_1_reworded")) if any(k.startswith("within_1_reworded") for k in met) else met["within_1"]
    hold_ar = min(v for k, v in met.items() if k.startswith("alert_recall_reworded")) if any(k.startswith("alert_recall_reworded") for k in met) else met["alert_recall"]
    gates = {"within +/-1 >= 0.80 (re-worded hold-out)": hold_w1 >= 0.80, "alert recall >= 0.90 (re-worded hold-out)": hold_ar >= 0.90}
    return registry.save("event_severity", "1.0.0", m, {
        "task": "news severity 1-10 (cheap pre-filter; the deployed classifier is the rubric/LLM in A6)", "data_hash": h,
        "algorithm": "TF-IDF + logistic regression", "baseline": "rubric classifier (A6)", "features": ["tfidf(headline + summary)"],
        "metrics": {**met, **cm}, "gates": gates, "passed_gate": all(gates.values()),
        "limitations": "Templated synthetic headlines; the re-worded hold-outs were written by the developer, not an independent annotator."})


# ------------------------------------------------------------------ item matcher
_UNIFY = [(r"(\d+(?:\.\d+)?)\s*mva", lambda m: f"{float(m.group(1)) * 1000:g}kva"), (r"(\d+(?:\.\d+)?)\s*mw", lambda m: f"{float(m.group(1)) * 1000:g}kw")]


def _unify(s: str) -> str:
    s = s.lower()
    for rx, fn in _UNIFY:
        s = re.sub(rx, fn, s)
    return s.replace(" ", "")


def _nums(s: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", s.replace(",", "")))


def match_features(a: str, b: str) -> list[float]:
    la, lb = a.lower(), b.lower()
    ta, tb = set(re.findall(r"[a-z]+", la)), set(re.findall(r"[a-z]+", lb))
    na, nb = _nums(_unify(a).replace("kv", " kv ")), _nums(_unify(b).replace("kv", " kv "))
    return [difflib.SequenceMatcher(None, la, lb).ratio(), len(ta & tb) / max(len(ta | tb), 1),
            float(len(na & nb) > 0), float(na == nb), float(bool(na) and bool(nb) and not (na & nb))]


def train_item_matcher() -> dict:
    df, h = _load("item_matcher", "item_matching/item_pairs.csv")
    X = np.array([match_features(r.name_a, r.name_b) for r in df.itertuples()])
    tr, va, te = ((df.split == s).values for s in ("train", "val", "test"))
    m = LogisticRegression(max_iter=1000).fit(X[tr], df.is_match[tr])
    f1 = float(f1_score(df.is_match[te], m.predict(X[te])))
    iso, cm, _ = calibrate(m.predict_proba(X[va])[:, 1], df.is_match[va].values, m.predict_proba(X[te])[:, 1], df.is_match[te].values)
    m.calibrator_ = iso
    gates = {"F1 >= 0.85": f1 >= 0.85}
    lim = "No embedding feature or LLM tie-break yet."
    if not cm.get("calibrator_passed_gate", False):
        lim += " Its probability calibrator failed ECE <= 0.08, so probabilities are shown uncalibrated (flagged in reports/calibration.md)."
    return registry.save("item_matcher", "1.0.0", m, {"task": "same item across documents", "data_hash": h,
                                                      "algorithm": "logistic regression on string/numeric agreement features",
                                                      "features": ["string_similarity", "token_jaccard", "shares_number", "same_numbers", "conflicting_numbers"],
                                                      "baseline": "ask the user", "metrics": {"f1": f1, **cm}, "gates": gates,
                                                      "passed_gate": all(gates.values()), "limitations": lim})


# ------------------------------------------------------------------ price anomaly (rules, registered for its gate)
def _anomaly_rows(g: pd.DataFrame) -> list[dict]:
    return [dict(line_id=r.line_id, vendor=r.vendor, scope_item=r.scope_item, spec_quantity=r.spec_quantity, quoted_quantity=r.quoted_quantity,
                 unit_price=r.unit_price_inr) for r in g.itertuples()]


def _anomaly_features(df: pd.DataFrame) -> pd.DataFrame:
    """Per line: robust z of log unit price vs peers on the same scope line, and |log(quoted/spec quantity)|."""
    from app.rules.leveling_rules import robust_z
    rows = []
    for (_, scope), g in df.groupby(["package_id", "scope_item"]):
        for r in g.itertuples():
            peers = g[(g.vendor != r.vendor) & (g.unit_price_inr > 0)].unit_price_inr.values
            z = robust_z(np.log(peers), float(np.log(r.unit_price_inr))) if len(peers) >= 3 and r.unit_price_inr > 0 else 0.0
            qr = abs(np.log(max(r.quoted_quantity, 1e-9) / max(r.spec_quantity, 1e-9))) if r.spec_quantity else 0.0
            rows.append({"line_id": r.line_id, "abs_z": abs(float(np.nan_to_num(z))), "qty_dev": float(qr)})
    return df[["line_id"]].merge(pd.DataFrame(rows), on="line_id", how="left").fillna(0.0)


def _pr(y, p) -> dict:
    y, p = np.asarray(y, bool), np.asarray(p, bool)
    return {"precision": float((y & p).sum() / max(p.sum(), 1)), "recall": float((y & p).sum() / max(y.sum(), 1))}


def train_price_anomaly() -> dict:
    from app.rules.leveling_rules import detect_line_anomalies
    df, h = _load("price_anomaly", "price_anomaly/bid_lines.csv")
    z = 3.5
    flags: dict = {}
    for _, g in df.groupby("package_id"):
        flags.update(detect_line_anomalies(_anomaly_rows(g), z_threshold=z))
    df["rule_flag"] = df.line_id.isin(flags)
    tr, va, te = _splits(df)
    met = {**{f"test_{k}": v for k, v in _pr(te.is_anomaly, te.rule_flag).items()}, **{f"val_{k}": v for k, v in _pr(va.is_anomaly, va.rule_flag).items()}}
    # SHOULD: Isolation Forest on engineered features, OR-ed with the rule; contamination tuned on val
    feats = _anomaly_features(df).set_index("line_id").loc[df.line_id].values
    is_tr, is_va, is_te = (df.split == "train").values, (df.split == "val").values, (df.split == "test").values
    best = None
    for c in (0.02, 0.05, 0.08):
        ifo = IsolationForest(n_estimators=200, contamination=c, random_state=SEED).fit(feats[is_tr])
        pv = (ifo.predict(feats[is_va]) == -1) | df.rule_flag.values[is_va]
        f = f1_score(df.is_anomaly.values[is_va], pv)
        if best is None or f > best[0]:
            best = (f, c, ifo)
    pt = (best[2].predict(feats[is_te]) == -1) | df.rule_flag.values[is_te]
    rule_val_f1 = f1_score(va.is_anomaly, va.rule_flag)
    met["isolation_forest_variant"] = {"contamination": best[1], "val_f1": float(best[0]), "rule_val_f1": float(rule_val_f1),
                                       **{f"test_{k}": v for k, v in _pr(df.is_anomaly.values[is_te], pt).items()},
                                       "used": bool(best[0] > rule_val_f1)}
    gates = {"recall >= 0.80": met["test_recall"] >= 0.80, "precision >= 0.70": met["test_precision"] >= 0.70}
    return registry.save("price_anomaly", "1.0.0", RuleModel({"z_threshold": z, "quantity_rule": True}), {
        "task": "flag suspicious bid lines (BR-24)", "data_hash": h, "algorithm": "robust z-score (MAD) on log unit price vs peers + quantity-vs-spec rule",
        "baseline": "no flags", "features": ["log unit price vs package peers (robust z)", "quoted vs spec quantity"], "metrics": met, "gates": gates, "passed_gate": all(gates.values()),
        "limitations": "Isolation Forest variant is reported but not used unless it beats the rule on val F1. Synthetic packages."})


# ------------------------------------------------------------------ clause classifier (baseline the LLM must beat)
def train_clause_classifier() -> dict:
    from app.rules.leveling_rules import classify_clause
    df, h = _load("clause_classifier", "bid_clauses/clauses.csv")
    tr, va, te = _splits(df)
    best = None
    for C in (0.5, 2.0, 8.0):                                   # tuned on val only
        m = Pipeline([("t", TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True)), ("l", LogisticRegression(max_iter=3000, C=C))]).fit(tr.text, tr.clause_type)
        f = f1_score(va.clause_type, m.predict(va.text), average="macro")
        if best is None or f > best[0]:
            best = (f, C, m)
    m = best[2]
    met = {"test_macro_f1": float(f1_score(te.clause_type, m.predict(te.text), average="macro"))}
    unseen_f1, unseen_exr = [], []
    for tag, f in (("reworded_A", "clauses_reworded_SYNTHETIC.csv"), ("reworded_B", "clauses_reworded_B_SYNTHETIC.csv")):
        hd = validate.check(pd.read_csv(DATA / "holdout" / f), "clause_holdout", f)
        p = m.predict(hd.text)
        mf, ex = float(f1_score(hd.clause_type, p, average="macro")), float(recall_score(hd.clause_type == "EXCLUSION", p == "EXCLUSION"))
        rp = np.array([classify_clause(t).clause_type for t in hd.text])
        met[f"macro_f1_{tag}"], met[f"exclusion_recall_{tag}"] = mf, ex
        met[f"rules_macro_f1_{tag}"] = float(f1_score(hd.clause_type, rp, average="macro"))
        met[f"rules_exclusion_recall_{tag}"] = float(recall_score(hd.clause_type == "EXCLUSION", rp == "EXCLUSION"))
        unseen_f1.append(mf)
        unseen_exr.append(ex)
    gates = {"macro-F1 >= 0.85 on unseen phrasings": min(unseen_f1) >= 0.85, "EXCLUSION recall >= 0.90 on unseen phrasings": min(unseen_exr) >= 0.90}
    return registry.save("clause_classifier", "1.0.0", m, {
        "task": "bid clause type (baseline the LLM extraction must beat)", "data_hash": h, "algorithm": "TF-IDF + logistic regression",
        "hyperparameters": {"C": best[1]}, "features": ["tfidf(text) word 1-2 grams"], "baseline": "deterministic clause rules (app/rules/leveling_rules.py)", "metrics": met,
        "gates": gates, "passed_gate": all(gates.values()),
        "limitations": "Trained on templated clauses; the unseen-phrasing hold-outs are developer-written. A3 decides with its rules; "
                       "this model is a measured baseline, not used for decisions."})


TRAINERS = {"lead_time": train_lead_time, "vendor_risk_rank": train_vendor_risk, "event_severity": train_event_severity,
            "item_matcher": train_item_matcher, "price_anomaly": train_price_anomaly, "clause_classifier": train_clause_classifier}


def load_model(name: str):
    """Returns (model, card) only when the model is active and passed its gate, else (None, card|None)."""
    return registry.load_model(name)


def calibrated(model, p):
    """Apply a model's isotonic calibrator when it has one."""
    cal = getattr(model, "calibrator_", None)
    return cal.predict(np.atleast_1d(p)) if cal is not None else np.atleast_1d(p)


if __name__ == "__main__":
    names = list(TRAINERS) if len(sys.argv) < 2 or sys.argv[1] == "all" else sys.argv[1:]
    for n in names:
        c = TRAINERS[n]()
        print(f"{n}@{c['version']}: passed_gate={c['passed_gate']} active={c['active']} "
              f"{json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in c['metrics'].items() if not isinstance(v, dict)})}")
