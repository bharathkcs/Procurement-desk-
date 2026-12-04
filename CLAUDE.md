# CLAUDE.md

Start with `HANDOFF.md`. It has the setup, the status, the decisions already made, and the TODO list in priority order (section 5).

Rules:
- `LLM_MODE=off`: never call a real LLM or embedding provider. Tests use injected fakes.
- Ask before adding a package that isn't in `HANDOFF.md` section 2.
- Make database changes only as additive Alembic migrations.
- Keep the UI stack: Next.js static export with custom CSS.
- Use synthetic data only; never commit `.env` or secrets.
- Test command: `cd backend && .venv/Scripts/python -m pytest -q`. The baseline is 653 passed, 9 skipped; keep it green.
- The spec is `docs/specification/Procurement_Desk_Requirements_Specification.md`.
