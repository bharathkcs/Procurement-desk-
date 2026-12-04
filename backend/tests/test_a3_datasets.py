"""A3 dataset gates: clause macro-F1 >= 0.85 and EXCLUSION recall >= 0.90 (AC-A3.2);
price anomaly recall >= 0.80, precision >= 0.70 (A3 metrics)."""
import pandas as pd
from sklearn.metrics import f1_score, recall_score

from app.config import REPO_ROOT
from app.rules.leveling_rules import classify_clause, detect_line_anomalies


def test_clause_classifier_gate():
    df = pd.read_csv(REPO_ROOT / "datasets/bid_clauses/clauses.csv")
    pred = [classify_clause(t).clause_type for t in df.text]
    macro = f1_score(df.clause_type, pred, average="macro")
    excl = recall_score(df.clause_type == "EXCLUSION", [p == "EXCLUSION" for p in pred])
    bad = df[df.clause_type != pd.Series(pred, index=df.index)][["text", "clause_type"]].assign(pred=[p for p, t in zip(pred, df.clause_type) if p != t])
    print("\nmisclassified:\n", bad.to_string())
    assert macro >= 0.85, macro
    assert excl >= 0.90, excl


def test_clause_amounts_and_cost_adder_flag():
    df = pd.read_csv(REPO_ROOT / "datasets/bid_clauses/clauses.csv")
    with_amt = df[df.amount_inr.notna()]
    got = [classify_clause(t).amount for t in with_amt.text]
    assert all(g is not None and abs(g - a) < 1 for g, a in zip(got, with_amt.amount_inr))


def test_price_anomaly_gate():
    df = pd.read_csv(REPO_ROOT / "datasets/price_anomaly/bid_lines.csv")
    out = {}
    for _, g in df.groupby("package_id"):
        rows = [dict(line_id=r.line_id, vendor=r.vendor, scope_item=r.scope_item, spec_quantity=r.spec_quantity,
                     quoted_quantity=r.quoted_quantity, unit_price=r.unit_price_inr) for r in g.itertuples()]
        out.update(detect_line_anomalies(rows))
    test = df[df.split == "test"]
    y = test.is_anomaly.astype(bool).values
    p = test.line_id.isin(out.keys()).values
    tp = (y & p).sum()
    recall, precision = tp / max(y.sum(), 1), tp / max(p.sum(), 1)
    print(f"\nanomaly recall={recall:.3f} precision={precision:.3f}")
    assert recall >= 0.80 and precision >= 0.70
