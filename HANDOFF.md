# Procurement Desk: handoff

**Status on 2026-12-04:** most of the spec is built. Backend tests pass: **653 passed, 9 skipped** on SQLite, about 50 s. The rest of this file covers what is done, what is partial and what to do next, in priority order.

- The spec is `docs/specification/Procurement_Desk_Requirements_Specification.md`. It is the source of truth.
- `README.md` describes the product.
- `docs/adr/` holds the architecture decision records (ADRs).

---

## 1. Set up and verify (do this first)

```bash
# Backend: Python 3.12+ (3.14 used). numpy in the lockfile needs Python >= 3.12.
cd backend
py -3.14 -m venv .venv            # Windows; on Linux/macOS: python3.12 -m venv .venv
.venv/Scripts/python -m pip install -r requirements.lock
.venv/Scripts/python -m pip install -e ".[test,dev]"   # pytest, hypothesis, pytest-cov, respx, moto[server], ruff, mypy
.venv/Scripts/python -m pytest -q                      # expect 653 passed, 9 skipped

# Frontend (Next.js static export, served by FastAPI)
cd ../web && npm ci && npx tsc --noEmit && npm run build
```

- The 9 skips are environment-gated: PostgreSQL, ClamAV, Tesseract languages and similar.
- `moto[server]` is needed by the S3 test, because it pulls in flask.
- The optional bge-m3 embeddings come from `pip install -r requirements-embeddings.lock` (torch, about 4.6 GB of model weights). They are not needed for the tests.
- Docker: `make up` brings the stack up. Other profiles are `ollama`, `clamav` and `observability`.
- Copy `.env.example` to `.env`. Never commit `.env`.

## 2. Ground rules (decisions already made, do not reopen)

**LLM**
- No LLM provider is approved yet. `LLM_MODE=off` is the default, and `tests/conftest.py` forces it.
- Never call a real provider. Tests inject a fake transport with `router.set_transport(...)` (see `tests/test_llm_router.py`).
- Every agent has a deterministic path that must keep working with no LLM (ADR 0001).

**Approved packages**
- litellm, instructor, langgraph, langgraph-checkpoint-postgres, langgraph-checkpoint-sqlite, lightgbm, sentence-transformers (bge-m3), pgvector.
- Dev tools: ruff, mypy, pytest-cov, hypothesis.
- Ask before adding anything else. pandera, for example, was **not** approved; `app/ml/validate.py` does its checks by hand instead.

**UI and data**
- Keep the current UI stack: Next.js static export with custom CSS. Do not migrate to Tailwind, shadcn, TanStack, react-pdf or next-intl (ADR 0003).
- Database changes are **additive Alembic migrations** only.
- `passport_events`, `llm_calls` and `config_history` are append-only. On Postgres, triggers enforce this.
- No production access and no real secrets. Use synthetic data only; the datasets are marked `_SYNTHETIC`.

## 3. Layout

| Path | What |
|---|---|
| `backend/app/agents/a1_intake … a8_alternatives` | The 8 agents |
| `backend/app/rules/` | Deterministic rules engine (units, leveling, submittal, vendor) |
| `backend/app/llm/` | `router.py` (roles REASONING, EXTRACTION, FAST, VISION, JUDGE; modes off/cloud/local/hybrid; budget, cache, retries, `llm_calls` log), `registry.py` + `prompts/**.vN.md` (Jinja, StrictUndefined), `schemas.py`, `costs.py` (prices never guessed) |
| `backend/app/trust/` | Citation, number, fabrication and injection guards; confidence formula + calibration |
| `backend/app/rag/` | Ask-why: chunking, store (pgvector/tsvector), embed, hybrid retrieval with RRF, rerank and MMR, memory (ADR 0006) |
| `backend/app/conductor/` | Outbox + Celery + LangGraph graphs (ADR 0005). `CONDUCTOR_GRAPHS=off` falls back to the outbox only |
| `backend/app/ml/` | LightGBM lead time (CQR intervals, SHAP), vendor risk, price anomaly, item matcher, registry with gates, calibrate, monitor |
| `backend/app/api/` | REST routes. `routes_admin_ext.py` holds the spec 22.7 admin routes |
| `backend/app/persist.py` | Writes the normalised section 7 tables from each agent run |
| `backend/migrations/versions/` | `2d3e…` initial, `e6b5…` section 7 / 22.6 tables (51 tables total) |
| `web/` | Next.js app |
| `frontend/` | Legacy static pages (admin console `admin.html`, portal) |
| `config/*.yaml` | Runtime config (watch, risk, lanes, model_costs, …) |
| `models/` | Trained model artifacts and model cards (committed) |
| `reports/` | ml_gates, calibration, eval_agents, bench, security … |
| `scripts/eval_agents.py` | `make eval`: 45/49 gates pass, no hard failures |

## 4. Done in this round (verified by tests unless noted)

- **Schema:** spec section 7 and 22.6 tables added (51 total) with an additive migration. `tests/test_migrations.py` runs upgrade → `alembic check` → downgrade → upgrade.
- **Config:** all spec environment variables are declared in `app/config.py`. Startup validation fails hard in production and only warns in dev. Runtime config keeps its history and can revert to an earlier version.
- **LLM layer:** router, registry and 18 prompts with golden fixtures (`tests/prompts/`). Cost table, app cache, a Redis concurrency semaphore, the monthly budget, and the Langfuse hook. Tests: `test_llm_router.py` and `test_llm_agents.py` (27).
- **Agents:** A1–A8 use the LLM when it is available and fall back to the rules when it is not; LLM output is used only after the trust checks pass. Also added: vision parsing for scanned pages (`parsing/vision.py`) and the grounding report.
- **RAG:** structure-aware chunking, a persisted `chunks` table, hybrid retrieval, cross-encoder support, conversation memory and judge verification. On the LSA fallback embedder: traps 20/20, held-out 28/30.
- **Conductor:** LangGraph package and item graphs. Award approval uses interrupt and resume. Checkpointing uses SQLite or Postgres. The corrections API and the daily and Monday digest are in place. Tests: `test_conductor_spec.py` (17).
- **ML:** lead_time (LightGBM), vendor_risk_rank, price_anomaly and item_matcher pass their gates and are active. event_severity and clause_classifier **fail** their gates, so they are inactive and the rules are used instead (`reports/ml_gates.md`). Calibration results are in `reports/calibration.md`. Tests: `test_ml_spec.py` (23).
- **Security:**
  - The portal is rate-limited to 30 requests a minute per token and IP, and returns 429 with `Retry-After`.
  - Hypothesis found a ZIP path-traversal bug, which is fixed.
  - Property tests are in `test_properties.py`.
- **Admin API (spec 22.7):** 31 routes in `routes_admin_ext.py`, covering agents, features, nav, templates, geo-points, lanes, watch, AI models, the secrets test, integrations, project export and delete, analytics, maintenance, and config history and revert. Analytics sessions are in `app/analytics.py`. Tests: `test_api_spec.py` (25).
- **Live integrations:** the A2 registry and A6 RSS/news/weather providers, tested against respx mocks (`test_integrations_live.py`, 13).
- **Web:** new `/activity` page.
- **Infra:**
  - docker-compose: pgvector image, worker, beat, MCP server, and the ollama, clamav and langfuse profiles.
  - Dockerfile: `WITH_EMBEDDINGS` build argument.
  - Makefile: `up-offline`, `golden`, `record-prompts` and `calibrate` targets.
  - `pyproject.toml`: ruff and mypy configuration.
- **Docs:** ADRs 0001–0006.

## 5. TODO: what is left, in priority order

### A. Interrupted work (finish first)
1. **Admin console screens.** `frontend/admin.html` has no screens for the new admin API routes (see the route list in `backend/app/api/routes_admin_ext.py`). The work stopped here. Then run `npm run build` in `web/` again to confirm the web app still builds.
2. **ML admin hooks.** These come from the ML work:
   - `PATCH /ml-models/{name}` must call `app.ml.registry.set_active()`, or the `ml_models` table and the model files can disagree.
   - Model listings (admin and items) must filter out or label the 7 `calibrator_*` model cards.
   - Connect `app.ml.monitor.model_banners()` to an endpoint the UI shows, and schedule `monitor.check_and_deactivate()` in `conductor/tasks.py` beat.
3. **`backend/app/api/routes_core.py`:**
   - The file-upload endpoint must emit the `PROJECT_FILES_UPLOADED` outbox event (`conductor.outbox.emit`).
   - Confirming a proposed item match must write an `item_aliases` row.

### B. Verification not yet run
4. Run `ruff check backend/app backend/tests` and `mypy backend/app` (strict is configured) and fix the findings in new code.
5. Run `pytest --cov=app` and check that services and rules coverage is at least 80%.
6. Run `make eval` and `scripts/bench.py` again, then update `reports/`.
7. Run on PostgreSQL 16 + pgvector: set `TEST_DATABASE_URL` / `TEST_MIGRATION_URL` and run the suite. This has **never been run** for:
   - the pgvector and tsvector SQL paths;
   - `PostgresSaver`;
   - the append-only triggers;
   - the HNSW index.

### C. Docs
8. **`README.md`** is out of date:
   - It still says "There is no LLM in this release". Change it to: an LLM layer exists and is off by default.
   - Its test count is 487; it is now 653.
   - The SWG-01 lead time is now **54.8 / 67.3 / 82.9 weeks** (P10 / P50 / P90). The README still says 55–84.
   - The lead-time model row is now coverage 0.76, P50 within 20%: 0.80, MAE 7.91 vs 8.85.
9. **`docs/TRACEABILITY.md`:** rewrite it so every acceptance criterion is marked done, partial or not done, and include the deviations listed below.

### D. Known gaps and deviations (decide, or record honestly)
- **LLM features:** none of them have been run against a real model. The golden fixtures are hand-written (ADR 0004). Once a provider is approved, re-record them with `make record-prompts`.
- **Vision:** vision calls bypass part of the router (budget and concurrency).
- **Embeddings:** the bge-m3 and reranker weights were never downloaded or measured. The OpenAI and Voyage embedding providers are deliberately not wired.
- **Conductor:** the LangGraph checkpoint and the database commit happen separately. The outbox sweeper recovers, but a step may run twice (ADR 0005).
- **A4:** range requirements (for example "between X and Y") are skipped.
- **ML:**
  - event_severity and clause_classifier fail their gates and need better training data.
  - The item_matcher probability calibrator fails (ECE 0.108).
  - Lead-time tuning reuses the validation split.
  - The calibration evaluation sets are too easy to learn from.
- **Parsing:** Docling is not used; PyMuPDF is the primary parser.
- **Summary views:** the spec's `mv_*` materialised summary views were not built.
- **Flaky test:** `test_llm_agents.py` once failed on its own because a `checked_at` timestamp differed by one second between two runs.

## 6. Tips for working in this repo with Claude

- Read this file, then the relevant spec section, then the module docstrings. Every module states which spec sections it implements.
- Run the full suite after each change; it takes about 50 s.
- Tests use SQLite in a temporary directory and `LLM_MODE=off`. Nothing touches the network: respx and moto mock it.
- When you edit a model, add the column in a **new** Alembic revision and run `alembic check`.
