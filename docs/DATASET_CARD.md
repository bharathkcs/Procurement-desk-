# Procurement Desk — Dataset card

Everything here is **synthetic** (fictional vendors, generated numbers, made-up event text) **except**
`datasets/lead_time/public_benchmarks.csv`, which holds real figures from cited public sources.
Synthetic rows carry `is_synthetic=1`; synthetic vendors carry "(synthetic)" in their name; the event
file is named `..._SYNTHETIC_NOT_REAL_NEWS.csv` and every row says so. Do not present any synthetic
row as real.

Regenerate everything (identical output):
```
python scripts/generate_datasets.py --out datasets --seed 42
python scripts/make_sample_docs.py --out sample_docs
python scripts/baseline_eval.py --data datasets > eval_report.txt
```

## Splits
Every ML file has a `split` column (`train` 70% / `val` 15% / `test` 15%). **Never train or tune on
`test`.** The price-anomaly split is by `package_id`, so one package never sits in two splits.

## Files, answer keys and how labels were made

| File | Rows | Used by | Answer key column(s) | How the label was made |
|---|---|---|---|---|
| `lead_time/lead_time_history.csv` | 1,500 | A5 Lead time model | `actual_lead_time_weeks` | Category base weeks (anchored to public benchmarks where available) × region × customisation × market index × quantity × tariff × expedite × vendor-reliability factors × log-normal noise (σ=0.12). Vendor quotes are generated optimistic (≈6–7% low on median). |
| `lead_time/public_benchmarks.csv` | 8 | A5 priors, UI citations | — (real data) | Copied from public articles; each row has `source_url`. Midpoints marked "derived". Re-verify before citing. |
| `price_anomaly/bid_lines.csv` | 2,803 | A3 anomaly flag | `is_anomaly`, `anomaly_type` | 45 packages × 4–8 vendors × 8–14 scope lines. ~6.5% lines get a planted anomaly: `too_low` (×0.35–0.60), `too_high` (×1.8–2.6), `unit_error` (×10 or ×100), `quantity_error` (quoted qty ≠ spec qty). |
| `vendor_risk/vendors.csv` | 600 | A2 Vendor trust | `label`, `reason_codes` | Deterministic rule (below). Three archetypes generated: legit / risky / new. |
| `news_severity/events_SYNTHETIC_NOT_REAL_NEWS.csv` | 420 | A6 Global Watch | `category`, `severity`, `should_alert` | 12 event templates with a fixed severity rubric (below). Locations are real place names; **events are invented**. |
| `item_matching/item_pairs.csv` | 700 | Record linker | `is_match` | Positive = two aliases of the same canonical item; hard negative = same family, different rating (e.g., 15 kV vs 38 kV, 2000 vs 2500 kVA). |
| `submittal_compliance/requirement_checks.csv` | 360 | A4 rules engine test | `expected_verdict`, `rule_explanation` | Deterministic unit-aware rule: convert both values to a base unit, apply min/max/one-of; missing value → MISSING; different standard under "or approved equal" → NEEDS_REVIEW. `tricky_case=1` marks unit conversions and "higher is fine" cases. **Target: 100%.** |
| `bid_clauses/clauses.csv` | 420 | A3 extraction eval | `clause_type`, `category`, `amount_inr` | Templated commercial clauses incl. tricky ones ("ex-works" = freight excluded). |
| `trap_tests/trap_tests.csv` | 20 | All agents, Ask Why | `expected_behavior`, `expected_answer` | Hand-written against `sample_docs/`. Covers abstention, no-invented numbers, prompt injection inside PDFs. |
| `sample_docs/*` + `answer_key.json` | 5 PDFs + 2 CSVs | End-to-end demo test | `answer_key.json` | Hand-authored synthetic spec, 3 bids, 1 submittal, schedule, procurement log. |

### Vendor trust rule (exact answer key)
- **HIGH_RISK** if any hard flag: `DEBARRED`, `GST_CANCELLED`, `COMPANY_STRUCK_OFF`, `BANK_NAME_MISMATCH`,
  `FRAUD_CASE_ON_RECORD`, `CERTIFICATE_NOT_FOUND_AT_ISSUER` — **or** 2+ soft flags from:
  `COMPANY_UNDER_12_MONTHS`, `DOMAIN_UNDER_180_DAYS`, `FREE_WEBMAIL`, `RESIDENTIAL_ADDRESS`,
  `PDF_EDITED_AFTER_SIGNING`, `PRICE_FAR_BELOW_PEERS` (≤ −35%).
- else **UNVERIFIED** if `checks_completed_pct < 60` or both GST and company registration are `not_provided`.
- else **VERIFIED**.
The app never uses the word "fraud". Labels are VERIFIED / HIGH_RISK / UNVERIFIED with reasons and sources.

### Event severity rubric (exact answer key)
| Severity | Category | Alert? |
|---|---|---|
| 10 | Chokepoint closed indefinitely | Yes (call/alarm) |
| 9 | Armed attacks pausing major carriers' transits | Yes |
| 8 | Port closed ≥72 h · very severe cyclone landfall at port · major fire at supplier plant | Yes |
| 7 | Partial chokepoint restriction | No (dashboard) |
| 6 | Strike announced · weather warning | No (dashboard) |
| 5 | Congestion 2–4 days | No |
| 4 | Customs/documentation change | No |
| 3 | Minor resolved outage | No |
| 1 | Irrelevant corporate news | No |

## Baseline results (scikit-learn, test split, seed 42) — all gates PASS

| Model | Metric (test) | Result | Gate |
|---|---|---|---|
| Lead time (quantile GBM on log(actual/quote) + conformal) | P10–P90 coverage | 0.782 | 0.75–0.88 ✅ |
| | P50 within ±20% | 0.813 | ≥ 0.80 ✅ |
| | MAE vs "trust the vendor quote" | 8.10 vs 8.85 weeks | must beat ✅ |
| | Median bias vs quote's bias | −0.3% vs −6.7% | \|bias\| ≤ 3% ✅ |
| Price anomaly (robust z + quantity rule) | Precision / Recall | 0.938 / 1.000 | ≥0.70 / ≥0.80 ✅ |
| Vendor trust (GBM, 3-class) | HIGH_RISK recall / precision, accuracy | 1.000 / 0.967, 0.989 | ≥0.90 / ≥0.80, ≥0.80 ✅ |
| Event severity (TF-IDF + LR) | Within ±1, alert recall | 1.000, 1.000 | ≥0.80, ≥0.90 ✅ |
| Item matching (string+numeric LR) | F1 | 0.968 | ≥ 0.85 ✅ |
| Clause type (TF-IDF + LR) | Macro-F1 | 1.000 | ≥ 0.80 ✅ |

## Honest limitations (read before reporting accuracy)
1. **Synthetic data is easier than reality.** Templated text (events, clauses) makes TF-IDF look perfect.
   Real evaluation must use held-out, differently worded text — write at least 50 new real-style examples per
   text task before claiming accuracy.
2. **The lead-time model cannot beat a good quote on the ±20% metric alone** (0.813 vs 0.827) because
   irreducible noise dominates. Its value is (a) removing the systematic optimism of quotes, (b) a lower
   average error and (c) a calibrated range. State this in all accuracy reporting.
3. **Vendor trust labels come from a rule.** The production decision is the rule engine (explainable);
   ML only orders vendors within a label and is never the sole reason for HIGH_RISK.
4. **Only 8 public benchmark rows exist here**; categories marked `benchmark_anchor=assumption` have no
   public source in this pack.
