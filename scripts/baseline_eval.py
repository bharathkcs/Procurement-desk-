"""
Baseline training + evaluation for every ML dataset (scikit-learn only).
Purpose: prove each dataset is learnable, has no label leakage, and that the
acceptance gate is reachable. Production uses the models named in the specification
(LightGBM quantile + conformal, etc.); these baselines are the floor.

Run: python scripts/baseline_eval.py --data datasets > eval_report.txt
"""
import argparse
import difflib
import re

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import GradientBoostingClassifier, GradientBoostingRegressor
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (classification_report, f1_score, precision_score,
                             recall_score)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder


def gate(name, ok):
    print(f"  GATE {name}: {'PASS' if ok else 'FAIL'}")
    return ok


def lead_time(d):
    print("\n== Lead time (quantile GBM + split-conformal, CQR) ==")
    df = pd.read_csv(f"{d}/lead_time/lead_time_history.csv")
    cat = ["category", "rating_class", "manufacturer_region", "customization", "order_quarter"]
    num = ["quantity", "market_tightness_index", "tariff_exposure", "expedite_requested",
           "vendor_on_time_rate", "vendor_quoted_weeks"]
    pre = ColumnTransformer([("c", OneHotEncoder(handle_unknown="ignore"), cat), ("n", "passthrough", num)])
    tr, va, te = (df[df.split == s] for s in ("train", "val", "test"))
    # target = log(actual / vendor quote): the model learns how wrong quotes are, not lead time from scratch
    y = lambda x: np.log(x.actual_lead_time_weeks.values / x.vendor_quoted_weeks.values)
    models = {}
    for q in (0.1, 0.5, 0.9):
        m = Pipeline([("p", pre), ("g", GradientBoostingRegressor(loss="quantile", alpha=q, n_estimators=300,
                                                                  max_depth=2, learning_rate=0.05, random_state=0))])
        m.fit(tr, y(tr))
        models[q] = m
    # conformalized quantile regression (CQR) on validation set, target 80% interval
    lo, hi = models[0.1].predict(va), models[0.9].predict(va)
    scores = np.maximum(lo - y(va), y(va) - hi)
    n = len(scores)
    qhat = np.quantile(scores, min(1.0, np.ceil((n + 1) * 0.80) / n))
    quote = te.vendor_quoted_weeks.values
    act = te.actual_lead_time_weeks.values
    p10 = quote * np.exp(models[0.1].predict(te) - qhat)
    p90 = quote * np.exp(models[0.9].predict(te) + qhat)
    p50 = quote * np.exp(models[0.5].predict(te))
    cov = np.mean((act >= p10) & (act <= p90))
    within20 = np.mean(np.abs(p50 - act) / act <= 0.20)
    mae, mae_q = np.mean(np.abs(p50 - act)), np.mean(np.abs(quote - act))
    bias, bias_q = np.median((p50 - act) / act), np.median((quote - act) / act)
    print(f"  test rows={len(te)}  P10-P90 coverage={cov:.3f} (target 0.80, band 0.75-0.88)")
    print(f"  P50 within +/-20%={within20:.3f}  MAE={mae:.2f} wk  median bias={bias:+.3f}")
    print(f"  baseline 'trust vendor quote': within +/-20%={np.mean(np.abs(quote-act)/act<=0.2):.3f}  MAE={mae_q:.2f} wk  median bias={bias_q:+.3f}")
    print(f"  share of orders arriving later than quoted={np.mean(act > quote):.3f}")
    gate("coverage in [0.75,0.88]", 0.75 <= cov <= 0.88)
    gate("P50 within 20% >= 0.80", within20 >= 0.80)
    gate("MAE beats vendor-quote baseline", mae < mae_q)
    gate("|median bias| <= 0.03", abs(bias) <= 0.03)


def price_anomaly(d):
    print("\n== Price anomaly (robust z-score vs peers + quantity rule) ==")
    df = pd.read_csv(f"{d}/price_anomaly/bid_lines.csv")
    df["lup"] = np.log(df.unit_price_inr)
    g = df.groupby(["package_id", "scope_item"])["lup"]
    med = g.transform("median")
    mad = g.transform(lambda s: np.median(np.abs(s - np.median(s)))) * 1.4826
    mad = mad.clip(lower=0.05)
    z = (df.lup - med) / mad
    pred = ((z.abs() > 3.5) | (df.quoted_quantity != df.spec_quantity)).astype(int)
    te = df.split == "test"
    p, r = precision_score(df.is_anomaly[te], pred[te]), recall_score(df.is_anomaly[te], pred[te])
    print(f"  test lines={te.sum()}  precision={p:.3f} recall={r:.3f}")
    gate("recall >= 0.80", r >= 0.80)
    gate("precision >= 0.70", p >= 0.70)


def vendor_risk(d):
    print("\n== Vendor trust (gradient boosting, 3-class) ==")
    df = pd.read_csv(f"{d}/vendor_risk/vendors.csv")
    cat = ["gst_status", "company_status", "email_domain_type", "address_type"]
    num = ["company_age_months", "domain_age_days", "references_verified", "checks_completed_pct",
           "price_deviation_pct", "pdf_metadata_edited", "on_debarment_list", "fraud_court_cases",
           "bank_name_mismatch", "certificates_claimed", "certificates_checked", "certificates_verified"]
    pre = ColumnTransformer([("c", OneHotEncoder(handle_unknown="ignore"), cat), ("n", "passthrough", num)])
    m = Pipeline([("p", pre), ("g", GradientBoostingClassifier(random_state=0, n_estimators=300, max_depth=3))])
    tr, te = df[df.split != "test"], df[df.split == "test"]
    m.fit(tr, tr.label)
    pr = m.predict(te)
    print(classification_report(te.label, pr, digits=3))
    rec_hr = recall_score(te.label, pr, labels=["HIGH_RISK"], average="macro")
    prec_hr = precision_score(te.label, pr, labels=["HIGH_RISK"], average="macro")
    acc = np.mean(te.label.values == pr)
    gate("HIGH_RISK recall >= 0.90", rec_hr >= 0.90)
    gate("HIGH_RISK precision >= 0.80", prec_hr >= 0.80)
    gate("overall accuracy >= 0.80", acc >= 0.80)
    print("  note: production decision = deterministic rule engine (100% on this key); ML used for ranking/score only")


def news(d):
    print("\n== Event severity (TF-IDF + logistic regression) ==")
    df = pd.read_csv(f"{d}/news_severity/events_SYNTHETIC_NOT_REAL_NEWS.csv")
    df["text"] = df.headline + " . " + df.summary
    tr, te = df[df.split != "test"], df[df.split == "test"]
    m = Pipeline([("t", TfidfVectorizer(ngram_range=(1, 2), min_df=1)), ("l", LogisticRegression(max_iter=2000, C=5))])
    m.fit(tr.text, tr.severity)
    pr = m.predict(te.text)
    within1 = np.mean(np.abs(pr - te.severity.values) <= 1)
    exact = np.mean(pr == te.severity.values)
    alert_rec = recall_score(te.should_alert, (pr >= 8).astype(int))
    alert_prec = precision_score(te.should_alert, (pr >= 8).astype(int))
    print(f"  test={len(te)} exact={exact:.3f} within+/-1={within1:.3f} alert recall={alert_rec:.3f} precision={alert_prec:.3f}")
    gate("within +/-1 >= 0.80", within1 >= 0.80)
    gate("alert recall >= 0.90", alert_rec >= 0.90)
    print("  caution: templated synthetic text is easier than real news; re-evaluate the LLM rubric classifier on a real labelled sample")


def nums(s):
    return set(re.findall(r"\d+(?:\.\d+)?", s.lower().replace(",", "")))


def matching(d):
    print("\n== Item matching (string + numeric features, logistic regression) ==")
    df = pd.read_csv(f"{d}/item_matching/item_pairs.csv")

    def unify(s):
        s = s.lower()
        s = s.replace("2.5 mva", "2500 kva").replace("2.0 mva", "2000 kva").replace("0.5 mva", "500 kva")
        s = s.replace("2000 kw", "2 mw").replace("1500 kw", "1.5 mw")
        s = s.replace(" ", "")
        return s

    def feats(r):
        a, b = r.name_a.lower(), r.name_b.lower()
        ta, tb = set(re.findall(r"[a-z]+", a)), set(re.findall(r"[a-z]+", b))
        na, nb = nums(unify(r.name_a).replace("kv", " kv ")), nums(unify(r.name_b).replace("kv", " kv "))
        return [difflib.SequenceMatcher(None, a, b).ratio(), len(ta & tb) / max(len(ta | tb), 1),
                float(len(na & nb) > 0), float(na == nb), float(bool(na) and bool(nb) and not (na & nb))]
    X = np.array([feats(r) for r in df.itertuples()])
    tr, te = (df.split != "test").values, (df.split == "test").values
    m = LogisticRegression(max_iter=1000).fit(X[tr], df.is_match[tr])
    pr = m.predict(X[te])
    f1 = f1_score(df.is_match[te], pr)
    print(f"  test={te.sum()} F1={f1:.3f}")
    gate("F1 >= 0.85", f1 >= 0.85)
    print("  note: production adds embedding cosine + LLM tie-break for 0.4-0.6 band")


def clauses(d):
    print("\n== Bid clause type (TF-IDF baseline; LLM extractor must beat this) ==")
    df = pd.read_csv(f"{d}/bid_clauses/clauses.csv")
    tr, te = df[df.split != "test"], df[df.split == "test"]
    m = Pipeline([("t", TfidfVectorizer(ngram_range=(1, 2))), ("l", LogisticRegression(max_iter=2000, C=10))])
    m.fit(tr.text, tr.clause_type)
    pr = m.predict(te.text)
    f1 = f1_score(te.clause_type, pr, average="macro")
    print(f"  test={len(te)} macro-F1={f1:.3f}")
    gate("macro-F1 >= 0.80", f1 >= 0.80)
    print("  caution: clause phrasings repeat across splits; hold out unseen phrasings when testing the LLM")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="datasets")
    d = ap.parse_args().data
    lead_time(d); price_anomaly(d); vendor_risk(d); news(d); matching(d); clauses(d)
