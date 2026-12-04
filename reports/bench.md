# Models, cost and response time per run

| Run | Models | LLM tokens | Cost (USD) | Mean ms | p95 ms |
|---|---|---|---|---|---|
| A2 Vendor Trust (1 vendor) | rules + vendor_risk_rank (GBM) | 0 | 0.00 | 14 | 14 |
| A3 Bid Leveling (3 bids, incl. parsing) | rules | 0 | 0.00 | 9 | 9 |
| A4 Submittal Check (incl. parsing) | rules engine (pint) | 0 | 0.00 | 6 | 6 |
| A5 Lead Time | lead_time (quantile GBM + CQR) | 0 | 0.00 | 31 | 33 |
| A6 Global Watch (demo feed) | rubric classifier | 0 | 0.00 | 1 | 1 |
| A7 Delivery Risk (10,000 sims + what-ifs) | Monte Carlo (NumPy) | 0 | 0.00 | 6 | 8 |
| A8 Alternatives (3 datasheets) | rules engine | 0 | 0.00 | 13 | 13 |
| Ask why (one question) | BM25 + char TF-IDF, extractive | 0 | 0.00 | 1 | 2 |

No LLM is configured, so token use and cost are zero. Measured on this machine's CPU.
