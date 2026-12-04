# 0002 Keep the envelope as the run record and also write the section 7 tables

**Context.** The first release stored each agent's output only as the 8.1 JSON envelope in `agent_runs.envelope`. Section 7 specifies normalised tables (`leveling_runs`, `requirement_checks`, `risk_runs`, ...).

**Decision.** Migration `e6b57818ce57` adds every missing section 7 and 22.6 table (additive; nothing renamed or dropped). The envelope stays the canonical, append-only record of a run, because REST and MCP must return it byte-for-byte (AC-14.1). `app/persist.py` also writes each output into the normalised tables in the same transaction, for querying, Ask-why record chunks and audit. Two existing tables keep their names: `audit_log` serves as the spec's `admin_audit` and `usage_events` as `analytics_events`.

**Consequences.** Some data is stored twice. A test (`tests/test_migrations.py`) asserts the migrations and the models never drift. On PostgreSQL the migration also creates the pgvector HNSW index, the generated `tsvector` column with its GIN index, and append-only triggers on `passport_events`, `llm_calls` and `config_history` (12.7). `decisions` is not append-only because a pending card is resolved in place; every resolution is also stamped on the passport.
