# Procurement Desk

Eight specialist procurement agents for construction projects, built from the specification in `docs/specification/`. They collect bids, check vendors, level bids, review submittals, forecast lead times, simulate delivery risk, watch shipping routes and find alternative products. Each agent explains its answer with sources, gives a confidence, and hands decisions back to a person.

**Status:** everything in the spec that does not need a paid API key is built and tested. That covers all eight agents, the Next.js web app, the vendor portal, the admin console, the MCP server, the Celery/Redis conductor, S3/MinIO storage, OCR, Tamil and Hindi, and the evaluation harness. 487 tests pass (SQLite; the suite also runs on PostgreSQL 16), and 37 of 38 offline gates pass; the remaining gate falls back as the spec allows. **There is no LLM in this release.** Reading, classifying and answering are done by rules and small local models (see Limitations). `docs/TRACEABILITY.md` lists every acceptance criterion as done, partial or not done.

## Quick start

```
pip install -e backend      # Python 3.11+
make train                  # trains the ML models, writes model cards (only gate-passing models activate)
make web-build              # Next.js UI -> web/out (a pre-built copy is included; needs Node 20+ to rebuild)
make api                    # http://localhost:8000  (UI)  ·  /docs (API)
```
Open the app, enter a name and email, and click **Try the demo project**. The console URL is written to `data/admin_url.txt` on first start; you can also set `ADMIN_URL_TOKEN`.

| Command | What it does |
|---|---|
| `make test` | full suite: units, datasets, REST journeys, admin, MCP, outbox + Celery, S3 (moto), OCR, real-browser UI and axe tests (browser tests skip without Chrome) |
| `TEST_DATABASE_URL=postgresql+psycopg://... make test-pg` | same suite on Postgres |
| `make eval` / `make eval-offline` | every offline acceptance gate -> `reports/eval_agents.md`; the offline run blocks all outbound traffic |
| `make bench` · `make load` · `make a11y` · `make audit` | timings, Locust load test, axe scan, pip-audit + npm audit |
| `make web-dev` | Next.js dev server on :3000, proxying `/api` to :8000 |
| `make mcp` | MCP server over stdio (`--http` for streamable HTTP on :8765 with `MCP_AUTH_TOKEN`) |
| `make up` | builds the UI, then docker compose: Postgres, Redis, API/UI, Celery worker + beat, MCP |
| `make worker` / `make beat` | Celery worker and scheduler. Without `CELERY_BROKER_URL`, events run in-process from the same outbox. |

`UI=legacy make api` serves the earlier dependency-free UI in `frontend/` instead of the Next.js build.

## What the demo shows

1. **Bids close.** Three sealed bids open. A2 checks the vendors: A and C are Verified, while B is Unverified and comes with next steps. A3 levels the bids. B looks cheapest at 3.90 Cr, but it costs 4.20 Cr once freight (18 lakh) and testing (12 lakh) are added. Every number clicks through to the highlighted PDF line. The "note to AI reviewers" hidden in Vendor A's PDF is flagged and ignored. Vendor C is recommended at 4.00 Cr, and the award waits for you.
2. **Submittal.** A4 finds 12 kV and 45 °C deviating, and the type-test certificate is missing ("to follow"). 31.5 kA and 60 months comply, because the comparison is unit-aware. Verdict: revise and resubmit.
3. **Delivery.** A5 gives SWG-01 55–84 weeks (most likely 66). A7 runs 10,000 simulations and reports that the item **cannot** arrive by 15 Sep 2027. The what-if checkboxes show how much each action helps. A8 lists datasheet alternatives, each checked against the spec requirement by requirement.
4. **Global Watch.** Two independent sources report the Strait of Hormuz closed. That is severity 10, so it alerts for TX-02 by email, SMS and voice. A single-source attack report is capped at 7 and appears on the dashboard only.
5. **Ask why.** "Why not Vendor B?" is answered with verified citations. Questions with no answer in the documents are declined rather than made up.

## Measured results

| Check | Result |
|---|---|
| A4 rules engine, 360 cases · sample vs answer key | 360/360 · 9/9 |
| A3 leveled totals · A2 BR-10 rule | 3/3 · 600/600 |
| Clause classifier, re-worded hold-out B (untouched while tuning) | macro-F1 1.00, exclusion recall 1.00 |
| Event severity, re-worded hold-out | within ±1: 1.00, alert recall 1.00 |
| Lead-time model | coverage 0.78, P50 within 20%: 0.81, MAE 8.1 vs 8.8 weeks for vendor quotes |
| Vendor-risk model | HIGH_RISK recall 1.00, precision 0.97 |
| Email filing (20 test emails) · trap tests TT-01..20 | 20/20 · 20/20 |
| Ask, 30 held-out questions | 28/30 |
| Load: 22 users, 60 s, PostgreSQL | 0 failures; p95 under 200 ms except demo creation |
| Accessibility (axe-core, light + dark, 10 pages each) | 0 serious or critical violations |
| Dependencies: pip-audit, npm audit (web, tools) | 0 known vulnerabilities |

Details are in `reports/` (`eval_agents.md`, `bench.md`, `load.md`, `security.md`, `offline_vs_cloud.md`, `docker.md`).

## How it works

- **Rules decide; documents are evidence.** Verdicts, totals, labels and risk come from deterministic code: `rules/`, the pint unit engine and NumPy Monte Carlo. ML models rank vendors and forecast ranges, and only when they pass their gate.
- **No citation, no claim.** Every extracted value carries a quote that is re-checked against its page. Numbers in generated text are checked against the computed inputs. Ask why answers only from verified lines and decision records, and declines otherwise.
- **Prompt-injection defence.** The following text is flagged: text addressed to AI, white-on-white text, and text under 4 pt. It is excluded from extraction and retrieval and can never be cited.
- **People decide.** Awards, sending emails and accepting deviations are buttons, never chat.
- **Durable events.** Agent hand-offs go through a transactional outbox. A Celery worker (or the in-process runner) processes them idempotently, and a sweeper retries them. Failed jobs land in a dead-letter list with a Retry button.
- **One envelope everywhere.** REST, the UI and MCP all return the same result envelope.

## Layout

```
backend/app/
  agents/a1_intake … a8_alternatives   one package per agent
  rules/  trust/  parsing/ (PyMuPDF + Tesseract)  rag/  ml/  conductor/ (outbox, Celery, events)  notify/
  api/   mcp_server.py   runtime_config.py   storage.py (local / S3)
backend/tests/   backend/migrations/ (Alembic)
web/             Next.js 16 app (static export, served by FastAPI): app/ routes, components/, lib/
frontend/        admin.html (console), static/i18n (en/ta/hi), earlier plain-JS UI (UI=legacy)
config/  datasets/ (+ holdout/)  models/  data/  docs/  reports/  loadtest/  deploy/
```

## Limitations (read before trusting this with real bids)

- **No LLM.** The spec has an LLM read bids, specs and news and write the Ask-why answers. No model API key was available, so this release uses rules and local models, with clear plug-in points. Rules tuned on synthetic documents will miss wording they haven't seen. I wrote both re-worded hold-outs myself, so they share one writing style. Test with real bids before relying on the results.
- **Things that need keys or network access this build didn't have:** live vendor registries (GST/MCA/debarment), NewsAPI, live Gmail/Outlook/SMTP/Twilio sends, neural embeddings (bge-m3) and pgvector, and the GeoLite2 database. The clients, the OAuth flow and the fallbacks are written and tested with mocks. Without credentials, messages go to the outbox folder and vendors are checked against `data/mock_registry/`.
- **Calibration.** Model probabilities are calibrated with isotonic or sigmoid regression and gated on ECE. The item-matcher calibrator did not pass its gate, so it falls back as the spec allows. Agent-level confidence scores are still heuristic.
- **Ask why** misses 2 of 30 held-out questions. Tuning stopped there on purpose, to avoid overfitting.
- **Translations.** The Tamil and Hindi UI strings are my own and need review by a native speaker. Admins can override any string from the console.
- **Docker.** The compose stack was verified on locally built base images because Docker Hub was blocked. The production images (`postgres:16`, `redis:7`, `python:3.12-slim`) were not pulled.

All companies, products, people and news in the data are fictional and marked "(synthetic)".
