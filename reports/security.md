# Dependency and upload security (NFR-05, spec 19.1)

- `pip-audit -r backend/requirements.lock` (39 pinned runtime packages): **No known vulnerabilities found** (run 2026-12-04).
- `npm audit` in `web/` (Next.js 16.5.0, React 19.1.1 UI): **0 vulnerabilities** (run 2026-12-04).
- `npm audit` in `tools/` (axe-core, test-only): **0 vulnerabilities**.
- Upload safety tests: ZIP path traversal, nesting > 2, > 200 files / 500 MB, type by content, EICAR (built-in) and clamd protocol (`tests/test_a1.py`, `tests/test_integrations.py`).
- Token brute force: bid-link tokens are 256-bit; console tokens are rate-limited (10 failures/hour/IP) and compared in constant time (`tests/test_admin.py`).
Re-run with `make audit`.
