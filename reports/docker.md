# Docker compose run (2026-12-04)

Docker Hub is blocked from the build machine, so the run used `docker-compose.local.yml`: every service on a base image imported
from the host filesystem (`pdesk-base:local`, Python 3.13 + PostgreSQL 16 + Redis 7 + Tesseract 5). The production
`docker-compose.yml` (postgres:16, redis:7, python:3.12-slim) is the same file without the override and was not pulled.

Services: api: Up 51 seconds (healthy);beat: Up 35 seconds;mcp: Up 35 seconds;postgres: Up 2 minutes (healthy);redis: Up 2 minutes (healthy);worker: Up 35 seconds;

Checked against the running stack:
- `alembic upgrade head` on start; `/api/v1/readyz` = database ok, storage ok, queue "celery (redis ok)".
- Demo project through the REST API; the Celery worker processed every outbox event (SUBMITTAL_REVIEWED, LEAD_TIME_UPDATED x3,
  RISK_UPDATED x3, WATCH_EVENT_CONFIRMED x2: all done). Risk, alerts (severity 10 for TX-02, capped 7 for CH-03) as in tests.
- MCP over streamable HTTP: 401 without the bearer token; `initialize` succeeds with it.
- Admin console URL opens (200).
- Recreated api/worker/beat/mcp containers: data persisted (Postgres volume).

Re-run after the Next.js UI (2026-12-04): image rebuilt with `web/out`; `/`, `/items/`, `/package/` and `/b/{token}` return the
Next.js pages (200) from the container, and unknown paths return the same 404 page as a wrong console token.
