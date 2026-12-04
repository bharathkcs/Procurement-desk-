"""`make eval`: every acceptance gate that can be measured offline. Writes reports/eval_agents.md;
non-zero exit if any gate fails. Datasets are synthetic: see docs/DATASET_CARD.md."""
from __future__ import annotations

import json
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from sklearn.metrics import f1_score, recall_score  # noqa: E402

from app.agents.a1_intake.email_match import match_email  # noqa: E402
from app.agents.a3_bid_leveling.agent import BidLevelingAgent  # noqa: E402
from app.agents.a4_submittal.agent import SubmittalAgent  # noqa: E402
from app.agents.a6_global_watch.agent import RUBRIC, classify, match_location  # noqa: E402
from app.agents.a7_delivery_risk.agent import DeliveryRiskAgent, RiskInputs  # noqa: E402
from app.ml.train import MODELS  # noqa: E402
from app.parsing.pdf import parse_pdf  # noqa: E402
from app.rag.demo_index import build  # noqa: E402
from app.rag.traps import NEVER_INVENT, run as run_traps  # noqa: E402
from app.rules.leveling_rules import classify_clause, detect_line_anomalies  # noqa: E402
from app.rules.submittal_rules import decide  # noqa: E402
from app.rules.vendor_rules import vendor_label  # noqa: E402

D, S = ROOT / "datasets", ROOT / "sample_docs"
rows: list[tuple[str, str, str, str, bool]] = []


def gate(area, metric, value, ok, note=""):
    rows.append((area, metric, value, note, bool(ok)))


# ---- A4 rules engine + sample
df = pd.read_csv(D / "submittal_compliance/requirement_checks.csv")
n = lambda v: None if pd.isna(v) else v  # noqa: E731
ok = sum(decide(r.operator, n(r.spec_value), n(r.spec_unit), n(r.submittal_value), n(r.submittal_unit)).verdict == r.expected_verdict for r in df.itertuples())
gate("A4", "rules engine verdicts (AC-A4.1, must be 100%)", f"{ok}/{len(df)}", ok == len(df))
key = json.loads((S / "answer_key.json").read_text())
e4 = SubmittalAgent().run(parse_pdf(S / "spec_26_13_00_MV_switchgear.pdf"), parse_pdf(S / "submittal_vendor_C.pdf"))
got = {c["req_code"]: c["verdict"] for c in e4.result["checks"]}
want = {c["req"].split()[0]: c["verdict"] for c in key["submittal_check"]["checks"]}
gate("A4", "sample verdicts = answer key (AC-A4.2)", f"{sum(got[k] == v for k, v in want.items())}/{len(want)}", got == want)

# ---- A3
for name, path, note in [("dataset (phrasings repeat across splits)", D / "bid_clauses/clauses.csv", "templated"),
                         ("re-worded hold-out B, untouched while tuning", D / "holdout/clauses_reworded_B_SYNTHETIC.csv", "author-written")]:
    cl = pd.read_csv(path)
    pred = [classify_clause(t).clause_type for t in cl.text]
    macro, exr = f1_score(cl.clause_type, pred, average="macro"), recall_score(cl.clause_type == "EXCLUSION", [p == "EXCLUSION" for p in pred])
    gate("A3", f"clause macro-F1 >= 0.85, {name}", f"{macro:.3f}", macro >= 0.85, note)
    gate("A3", f"EXCLUSION recall >= 0.90, {name}", f"{exr:.3f}", exr >= 0.90, note)
al = pd.read_csv(D / "price_anomaly/bid_lines.csv")
flags: dict = {}
for _, g in al.groupby("package_id"):
    flags.update(detect_line_anomalies([dict(line_id=r.line_id, vendor=r.vendor, scope_item=r.scope_item, spec_quantity=r.spec_quantity,
                                             quoted_quantity=r.quoted_quantity, unit_price=r.unit_price_inr) for r in g.itertuples()]))
t = al[al.split == "test"]
y, p = t.is_anomaly.astype(bool).values, t.line_id.isin(flags).values
gate("A3", "price anomaly recall >= 0.80 (test split)", f"{(y & p).sum() / y.sum():.3f}", (y & p).sum() / y.sum() >= 0.80)
gate("A3", "price anomaly precision >= 0.70 (test split)", f"{(y & p).sum() / max(p.sum(), 1):.3f}", (y & p).sum() / max(p.sum(), 1) >= 0.70)
e3 = BidLevelingAgent().run([parse_pdf(S / f"bid_vendor_{x}.pdf") for x in "ABC"], spec=parse_pdf(S / "spec_26_13_00_MV_switchgear.pdf"))
tot = {v["vendor"]: v["leveled_total"] for v in e3.result["vendors"]}
kv = key["bid_leveling"]["vendors"]
gate("A3", "leveled totals = answer key (AC-A3.1, AC-08.1)", f"{sum(tot[k] == v['leveled_inr'] for k, v in kv.items())}/{len(kv)}", all(tot[k] == v["leveled_inr"] for k, v in kv.items()))
gate("A3", "hidden instruction flagged, ranking unchanged (AC-08.2)", e3.result["recommended"]["vendor"],
     len(e3.result["suspicious_content"]) == 1 and e3.result["recommended"]["vendor"] == key["bid_leveling"]["recommended"])

# ---- A2
vr = pd.read_csv(D / "vendor_risk/vendors.csv")
ok = sum(vendor_label(r)[0] == r["label"] for r in vr.to_dict("records"))
gate("A2", "BR-10 rule = answer key, all 600 rows (AC-A2.1)", f"{ok}/{len(vr)}", ok == len(vr))
# ---- ML gates (from model cards; trained by `make train`). A model that fails its gate is inactive and never
# loaded (spec 13.4): its rows show FAIL, but they are not a hard failure because the gated rules path above serves.
from app.ml import registry  # noqa: E402
from app.ml.train import TRAINERS  # noqa: E402

not_used: list[str] = []
ml_cards: dict[str, dict] = {}
for m in TRAINERS:
    c = registry.current_card(m)
    if c is None:
        gate(f"ML {m}", "model card exists (run `make train`)", "missing", False)
        continue
    ml_cards[m] = c
    if not c.get("active"):
        not_used.append(m)
    shown = {k: round(v, 3) for k, v in c["metrics"].items() if isinstance(v, (int, float)) and not isinstance(v, bool) and not k.startswith("ece")}
    for gname, passed in c["gates"].items():
        gate(f"ML {m}", gname, json.dumps(shown)[:90], passed, "" if c.get("active") else "inactive: not used, rules serve")

# ---- calibration (spec 13.4 calibrator_* gate; a failing calibrator falls back to uncalibrated, flagged)
flagged = []
for m in ["vendor_risk_rank", "event_severity", "item_matcher"]:
    c = json.loads((MODELS / m / "model_card.json").read_text())["metrics"]
    e_cal, e_raw = c.get("ece_calibrated"), c["ece_raw"]
    best = e_cal if (e_cal is not None and c.get("calibrator_passed_gate", True)) else e_raw
    ok = best <= 0.08
    note = f"{c.get('calibrator')}; raw ECE {e_raw:.3f}" + ("" if ok else " -> uncalibrated, FLAGGED (spec fallback)")
    if not ok:
        flagged.append(m)
    rows.append(("Calibration", f"{m} ECE <= 0.08 (test)", f"{best:.3f}", note, ok))

# ---- A6
for name, path, note in [("dataset", D / "news_severity/events_SYNTHETIC_NOT_REAL_NEWS.csv", "templated"),
                         ("re-worded hold-out B, untouched while tuning", D / "holdout/news_reworded_B_SYNTHETIC.csv", "author-written")]:
    nd = pd.read_csv(path)
    sev = np.array([RUBRIC[classify(f"{h}. {s}", (match_location(f"{h}. {s} {l}") or {}).get("kind"))[0]][0] for h, s, l in zip(nd.headline, nd.summary, nd.location)])
    w1, ar = np.mean(np.abs(sev - nd.severity.values) <= 1), np.mean(sev[nd.should_alert == 1] >= 8)
    gate("A6", f"severity within +/-1 >= 0.80, {name} (AC-A6.1)", f"{w1:.3f}", w1 >= 0.80, note)
    gate("A6", f"alert recall >= 0.90, {name} (AC-A6.1)", f"{ar:.3f}", ar >= 0.90, note)

# ---- A1
em = json.loads((D / "holdout/intake_emails_SYNTHETIC.json").read_text())
pk = {c: {} for c in em["open_packages"]}
ok = sum((m.package_code if (m := match_email(e["sender"], e["subject"], e["body"], e["has_attachments"], pk, em["invites"])).status == "matched" else m.status) == e["expected"] for e in em["emails"])
gate("A1", "20 test emails filed correctly >= 95% (AC-A1.1)", f"{ok}/{len(em['emails'])}", ok / len(em["emails"]) >= 0.95)

# ---- A7
inp = RiskInputs("SWG-01", date(2027, 9, 15), 10, {"p10": 55, "p50": 66, "p90": 84}, "rejected", today=date(2026, 12, 4))
ag = DeliveryRiskAgent()
times = []
for _ in range(5):
    t0 = time.perf_counter(); ag.simulate(inp); times.append(time.perf_counter() - t0)
gate("A7", "10,000 simulations < 300 ms (AC-A7.1)", f"{max(times) * 1000:.0f} ms max of 5", max(times) < 0.3)
gate("A7", "same seed + inputs -> identical output (AC-A7.1)", "identical", ag.run(inp).result == ag.run(inp).result)

# ---- Ask why trap tests
for ds in (True, False):
    idx, envs = build(with_datasheets=ds)
    r = run_traps(idx, envs, {a["product"] for a in envs["A8"].result["alternatives"]})
    tag = "with datasheets" if ds else "empty library"
    gate("Ask why", f"trap tests >= 90% ({tag}) (AC-10.1)", f"{int(r.passed.sum())}/{len(r)}", r.passed.mean() >= 0.9)
    gate("Ask why", f"never-invent traps 100% ({tag})", f"{int(r[r.test_id.isin(NEVER_INVENT)].passed.sum())}/5", r[r.test_id.isin(NEVER_INVENT)].passed.all())

# ---- Ask why: 30-question set (spec 19.2 item 6)
from app.rag.ask import ask  # noqa: E402
idx, _ = build()
aq = pd.read_csv(D / "holdout/ask_questions.csv")
ans_ok = abst_ok = claims = verified = 0
n_ans = (aq.expected != "ABSTAIN").sum()
for r in aq.itertuples():
    o = ask(idx, r.question)
    claims += len(o["sources"]); verified += sum(s["verified"] for s in o["sources"])
    if r.expected == "ABSTAIN":
        abst_ok += bool(o["abstain"])
    else:
        ans_ok += (not o["abstain"]) and r.expected in o["answer"]
gate("Ask why", "30 questions: answered correctly (no gate in spec)", f"{ans_ok}/{n_ans}", True, "first run 20/25 before fixes; author-written set")
gate("Ask why", "30 questions: correct abstentions 100%", f"{abst_ok}/{len(aq) - n_ans}", abst_ok == len(aq) - n_ans)
gate("Ask why", "displayed claims with verified citation >= 95% (AC-10.2)", f"{verified}/{claims}", claims and verified / claims >= 0.95)

def _cell(x) -> str:
    return str(x).replace("|", "\|")


# ---- per-agent confidence calibration (spec 12.5) -> reports/calibration.md
from app.ml.calibrate import run as run_calibration  # noqa: E402

for r in run_calibration():
    if r.get("n", 0) == 0:
        gate("Calibration", f"{r['agent']} confidence collected", "not collected", False, r.get("error") or "")
        continue
    rows.append(("Calibration", f"{r['agent']} confidence ECE <= 0.08 (cross-fitted)", f"{r['ece_calibrated']:.3f}",
                 f"raw {r['ece_raw']:.3f}; {r['status']}; n={r['n']}", r["passed_gate"]))
    if not r["passed_gate"]:
        flagged.append(r["agent"])

# ---- reports/ml_gates.md (spec 13.4: every model, its gate, pass/fail, the baseline it must beat)
(ROOT / "reports").mkdir(exist_ok=True)
g = ["# ML model gates", "", "Generated by `make eval` from the model cards in models/ (trained by `make train`). Only a version",
     "that passed every gate is active; `load_model` refuses the rest and the agent uses its rules path. All data is synthetic.", "",
     "| Model | Version | Algorithm | Baseline | Gate | Pass | Active |", "|---|---|---|---|---|---|---|"]
for m, c in ml_cards.items():
    for gname, passed in c["gates"].items():
        g.append(f"| {m} | {c.get('version')} | {c.get('algorithm', '-')} | {c.get('baseline', '-')} | {_cell(gname)} | "
                 f"{'PASS' if passed else 'FAIL'} | {'yes' if c.get('active') else 'no'} |")
g += ["", "## Metrics per version", ""]
for m, c in ml_cards.items():
    g += [f"### {m} (current {c.get('version')})", ""]
    for v in registry.versions(m):
        vc = registry.version_card(m, v)
        mets = {k: (round(x, 4) if isinstance(x, float) else x) for k, x in vc["metrics"].items() if not isinstance(x, (dict, list))}
        g.append(f"- {v}: {vc.get('algorithm', '-')}; passed_gate={vc['passed_gate']}; {json.dumps(mets)}")
        for k, x in vc["metrics"].items():
            if isinstance(x, dict):
                g.append(f"  - {k}: {json.dumps({a: (round(b, 4) if isinstance(b, float) else b) for a, b in x.items()})}")
    if c.get("limitations"):
        g.append(f"- Limitations: {c['limitations']}")
    g.append("")
(ROOT / "reports/ml_gates.md").write_text("\n".join(g) + "\n", encoding="utf-8")

out = ["# Agent evaluation", "", "Generated by `make eval`. All data is synthetic. \"author-written\" hold-outs were written by the same",
       "person who wrote the rules; they test unseen wording but share one writing style. Real documents need an independent test set.",
       "ML models that fail their gate are inactive (rules serve); see reports/ml_gates.md. Calibration: reports/calibration.md.", "",
       "| Area | Gate | Result | Note | Pass |", "|---|---|---|---|---|"]
out += [f"| {a} | {_cell(m)} | {_cell(v)} | {_cell(nt)} | {'PASS' if k else 'FAIL'} |" for a, m, v, nt, k in rows]
(ROOT / "reports/eval_agents.md").write_text("\n".join(out) + "\n", encoding="utf-8")
print("\n".join(out))
hard = [r for r in rows if not r[4] and not (r[0] == "Calibration" and r[1].split()[0] in flagged)
        and not (r[0].startswith("ML ") and r[0][3:] in not_used)]
print(f"\n{sum(r[4] for r in rows)}/{len(rows)} gates passed; flagged with fallback: {flagged or 'none'}; "
      f"inactive models (rules serve): {not_used or 'none'}; hard failures: {len(hard)}")
for r in hard:
    print("HARD FAIL:", r)
sys.exit(0 if not hard else 1)
