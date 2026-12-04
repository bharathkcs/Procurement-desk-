# Requirements traceability

Status of every acceptance criterion and major component in `docs/specification/`. **Done** = implemented and verified by the named test or gate. **Partial** = works, with the stated gap. **Not done** = not built.

## Acceptance criteria (all 46 in the spec)

| ID | Status | Evidence / gap |
|---|---|---|
| AC-01.1 name 2-80 + valid email | Done | `test_api::test_identity_validation_and_cookie`, `test_ui` |
| AC-01.2 returning visit goes to dashboard | Done | `test_ui` (reload) |
| AC-01.3 no password field | Done | `test_api::test_welcome_notice_and_no_password_field`, `test_ui` |
| AC-01.4 usage notice + privacy link | Done | `GET /public/welcome`, `/privacy` |
| AC-02.1 items without ROS = "date needed", excluded from risk | Done | `test_api::test_demo_contents`, `test_journeys::test_risk_what_if_and_alternatives` |
| AC-02.2 proposals link to page/row | Done | `test_journeys::setup` |
| AC-03.1 32-byte URL-safe token, only SHA-256 stored | Done | `test_a1`, `test_journeys::test_bid_links_to_award` |
| AC-03.2 link only for its vendor/package until deadline + grace | Done | token hash lookup + `expires_at`; `test_bid_links_to_award` |
| AC-03.3 invitation carries RFQ ref | Done | `test_bid_links_to_award` |
| AC-04.1 type by content, size check, virus scan | Done (ClamAV when `CLAMAV_HOST` set; built-in EICAR check always) | `test_a1`, `test_api` |
| AC-04.2 closed link accepts nothing | Done | `test_bid_links_to_award` |
| AC-05.1 read-only mail scopes; never sends from mailbox | Done | `test_journeys::test_email_intake` |
| AC-05.2 no attachment + no price = correspondence | Done | `test_email_intake` |
| AC-06.1 bids sealed until deadline; open-early logged | Done | `test_bid_links_to_award`, `test_open_early_is_logged` |
| AC-07.1 the word "fraud" never appears | Done | `test_a2::test_word_never_appears` |
| AC-08.1 leveled totals = answer key | Done | `test_a3_sample`, `test_api`, `make eval` |
| AC-08.2 hidden instruction flagged, no effect | Done | `test_a3_sample`, `make eval` |
| AC-09.1 submittal verdicts = answer key | Done | `test_a4_sample`, `test_api` |
| AC-10.1 trap tests >= 90%, never-invent 100% | Done (20/20) | `test_ask`, `make eval` |
| AC-10.2 >= 95% of claims carry a verified citation | Done for the extractive generator (100% by construction) | `test_ask::test_all_displayed_claims_verified` |
| AC-10.3 Ask p95 < 8 s | Done (~2 ms, no LLM) | `make bench` |
| AC-11.1 no severity >= 8 alert on one source | Done | `test_a6`, `test_journeys::test_alerts_ack_and_snooze` |
| AC-14.1 MCP envelope = REST envelope | Done | `test_mcp::test_mcp_envelope_equals_rest` |
| AC-A1.1 20 test emails >= 95% filed | Done (20/20) | `test_a1`, `make eval` |
| AC-A1.2 `../` ZIP rejected; EICAR blocked | Done | `test_a1` |
| AC-A2.1 rule = answer key 100%; ML gate | Done (600/600; gate passed) | `test_a2`, `make eval` |
| AC-A2.2 no source = "not checked" | Done | `test_a2::test_check_without_source_is_not_checked` |
| AC-A3.1 leveled totals = answer key | Done | `test_a3_sample` |
| AC-A3.2 clause macro-F1 >= 0.85, EXCLUSION recall >= 0.90 on unseen phrasings | Partial | Passes (1.0/1.0) on the dataset and on a re-worded hold-out written by the developer, kept untouched while tuning. Before tuning, the rules scored 0.48 / 0.29 on unseen wording. Needs an independent hold-out and real bids. |
| AC-A4.1 rules engine 100% on 360 cases | Done | `test_rules_dataset` |
| AC-A4.2 sample verdicts = answer key | Done | `test_a4_sample` |
| AC-A6.1 alert recall >= 0.90, within-1 >= 0.80 on a re-worded hold-out | Partial | 1.0 / 1.0 on a developer-written re-worded hold-out. The deployed classifier is a keyword rubric, not the spec's LLM rubric. |
| AC-A6.2 single-source severity 10 -> dashboard at 7, no push | Done | `test_a6` |
| AC-A7.1 reproducible; 10,000 sims < 300 ms | Done (about 2-5 ms) | `test_a5_a7`, `make eval` |
| AC-A7.2 degenerate inputs -> exact arrival | Done | `test_a5_a7::test_a7_degenerate_exact_arrival` |
| AC-A8.1 empty library -> no products | Done | `test_a8`, traps TT-14 |
| AC-AD-01 wrong token = identical 404; 11th attempt blocked + logged | Done | `test_admin` |
| AC-AD-02 token never in logs/analytics/Referer | Done | `test_admin` |
| AC-AD-03 agent off: hidden, `skipped_disabled`, MCP `status: disabled` | Done (other processes pick it up within 5 s via cache expiry) | `test_admin`, `test_mcp` |
| AC-AD-04 feature off: UI hidden, API 403 `feature_disabled` | Done | `test_admin` |
| AC-AD-05 audit row with before/after/name/IP; revert | Done | `test_admin` |
| AC-AD-06 out-of-range rejected; locked settings | Done | `test_admin` |
| AC-AD-07 secrets shown as last 4 only | Done | `test_admin` |
| AC-AD-08 UA classification; GeoIP city/country | Partial | User agents: done (`test_admin`). GeoIP lookup is tested against a generated mmdb (`test_integrations`), and `make geoip-update` fetches GeoLite2 with a MaxMind licence key. No database is bundled (licence; download blocked here), so location shows "unknown" until one is installed. |
| AC-AD-09 read-only session: every write 403 | Done | `test_admin` |
| AC-AD-10 failed-gate model cannot be activated | Done | `test_admin` |

## Components (spec sections) not covered by an AC

| Area | Status | Notes |
|---|---|---|
| Agents A1-A8 | Done | All eight, each returning the 8.1 envelope |
| Conductor event map (8.4) | Done, with a deviation | Transactional outbox → Celery worker + beat on Redis (in-process runner when no broker), idempotent handlers, sweeper recovery, dead letter with retry (`test_outbox` with real Redis + Celery; verified in docker compose). User decisions are `decisions` rows rather than LangGraph interrupts; LangGraph was not used. |
| Database + migrations | Done | Alembic migration; full suite passes on PostgreSQL 16 and SQLite |
| Object storage | Done | `storage.py`: local or S3/MinIO (`S3_BUCKET`, `S3_ENDPOINT_URL`); tested with moto (`test_storage_s3`) |
| LLM layer (section 11: router, prompts, golden tests, caching, cost) | **Not done** | No model API key was available. Extraction, classification and Ask-why answers are deterministic. Clear seams exist (`extract_bid`, `extract_requirements`, `extract_identity`, `classify`, `generate`) and verification runs on whatever they return. LLM cost is reported as 0. |
| Parsing: Docling, OCR/vision fallback | Partial | PyMuPDF text layer, with a Tesseract OCR fallback for pages without one (`test_ocr`). Docling and the vision-LLM fallback are not used (the latter needs an API key). |
| RAG embeddings (bge-m3, pgvector), cross-encoder rerank | Partial | BM25 + LSA dense vectors + character TF-IDF, RRF fusion, IDF-weighted rerank, MMR, abstain gate, full verification; 28/30 on a held-out question set. bge-m3 and pgvector could not be downloaded here (blocked), and there is no cross-encoder. |
| Ask-why LLM judge (entailment check, 10.6 step 4) | Not done | Steps 1-3 and 5-6 done |
| Confidence calibration (isotonic, ECE <= 0.08) | Partial | ML probabilities are calibrated (isotonic or sigmoid, chosen by CV) and gated on ECE; the item matcher fails its calibration gate and uses the spec fallback. Agent-level confidence values are still heuristic. |
| Email: Gmail/Outlook OAuth | Done in code, untested live | Signed state, callback with token exchange, encrypted tokens, refresh, read-only polling (`test_integrations` with mocked providers). Needs OAuth client credentials to run against a real mailbox. |
| Notifications: SMTP, Twilio SMS/WhatsApp/voice | Partial | Real clients written and tested against mocked servers (`test_integrations`); untested live (no credentials). Without credentials every message goes to the outbox folder (tested). |
| Global Watch live feeds (NewsAPI, GDELT, Open-Meteo) | Partial | Clients written to the spec's query shapes; untested (no network here). Demo uses a synthetic local feed. |
| Vendor registries (GST, MCA, debarment, WHOIS) | Partial | `MockRegistryProvider` per spec's demo mode; live providers are a plug-in interface, none implemented |
| Web frontend | Done | Next.js 16 / React 19 app (`web/`), statically exported and served by FastAPI. Covers UJ-01..UJ-13: dashboard, setup, packages, bid links, comparison with click-to-PDF highlight, award, vendors, items, passport, risk + what-if, submittal, alternatives, alerts, agents (with failed-job retry), Ask, settings, dark mode, and the vendor portal at `/b/{token}`. Tested with Playwright in Chrome (`test_ui`, including a vendor submitting through the portal) and axe-core (`test_a11y`). The admin console stays a separate page (`frontend/admin.html`). |
| Admin console (section 22) | Done | Secret URL, lockout, read-only token, settings registry with validation, agents, features, ML models, users, projects, analytics, audit + revert, health, maintenance, URL rotation, secrets, per-language content strings, template preview + test send, scheduled announcements, places/lanes editing, live people, failed jobs (`test_admin`, `test_admin_content`). The live view is a list, not a map. |
| i18n (Tamil/Hindi) | Done, needs review | English, Tamil and Hindi UI (`test_ui` switches to Tamil). The translations are the developer's and need native review; admins can override any string. |
| MCP server (14.1) | Done | 13 tools, stdio + streamable HTTP with bearer token; tested in-process and over stdio |
| `make eval`, `make bench`, `make e2e` | Done | `reports/eval_agents.md` (37/38 gates; the item-matcher calibration gate falls back as the spec allows), `reports/bench.md` |
| `make eval-offline` / Ollama profile | Partial | `make eval-offline` blocks all outbound traffic: 0 attempts, exit 0 (`reports/offline_vs_cloud.md`). There is no Ollama profile, because there is no LLM layer to point it at. |
| Accessibility (axe), load test (Locust), pip-audit | Done | axe: 0 serious/critical in light and dark (`test_a11y`); Locust: 22 users, 0 failures (`reports/load.md`); pip-audit and npm audit: 0 known vulnerabilities (`reports/security.md`) |
| `docker compose up` | Done, on local base images | Postgres, Redis, API, worker, beat and MCP all ran and passed the checks in `reports/docker.md`. Docker Hub was blocked, so base images were built locally (`docker-compose.local.yml`). |
