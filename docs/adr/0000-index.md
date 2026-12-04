# Architecture decision records

Short records of decisions that shape the code, as required by NFR-10. Each says what was decided, why, and what it costs.

| # | Decision | Status |
|---|---|---|
| [0001](0001-deterministic-first-llm-optional.md) | Deterministic rules first; the LLM is optional and off by default | Accepted |
| [0002](0002-envelope-plus-normalised-tables.md) | Keep the 8.1 envelope as the run record and also write the section 7 tables | Accepted |
| [0003](0003-ui-static-export-custom-css.md) | Next.js static export served by FastAPI; no Tailwind/shadcn/TanStack | Accepted |
| [0004](0004-golden-fixtures-hand-written.md) | Prompt golden fixtures are hand-written until a provider is approved | Accepted |
| [0005](0005-conductor-outbox-and-langgraph.md) | Transactional outbox + Celery dispatch, LangGraph graphs for long-running flows | Accepted |
| [0006](0006-retrieval-stack.md) | Retrieval: pgvector + tsvector on Postgres, in-memory hybrid on SQLite, optional bge-m3 | Accepted |
