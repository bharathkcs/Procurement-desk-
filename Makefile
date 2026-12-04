.PHONY: web-install web-build web-dev install train test test-pg eval bench e2e api mcp up up-offline ollama-pull down rotate-admin-url migrate golden record-prompts calibrate worker beat eval-offline audit a11y load geoip-update
PY ?= python3

install:            ## Python dependencies
	$(PY) -m pip install -e backend

train:              ## Train ML models, write model cards (only gate-passing models are active)
	cd backend && $(PY) -m app.ml.train all

test:               ## Full test suite (SQLite)
	cd backend && SCHEDULER=off $(PY) -m pytest -q

test-pg:            ## Same suite against Postgres: TEST_DATABASE_URL=postgresql+psycopg://... make test-pg
	cd backend && SCHEDULER=off $(PY) -m pytest -q

eval:               ## Every offline acceptance gate -> reports/eval_agents.md
	$(PY) scripts/eval_agents.py

bench:              ## Models, cost and response time per run -> reports/bench.md
	$(PY) scripts/bench.py

e2e:                ## End-to-end over sample_docs (journeys + answer key)
	cd backend && SCHEDULER=off $(PY) -m pytest -q tests/test_journeys.py tests/test_api.py tests/test_ask.py

migrate:
	cd backend && $(PY) -m alembic upgrade head

api:                ## Dev server on http://localhost:8000 (UI at /, API docs at /docs)
	cd backend && $(PY) -m uvicorn app.main:app --reload --port 8000

mcp:                ## MCP server over stdio (use --http for streamable HTTP on :8765)
	cd backend && $(PY) -m app.mcp_server

up: web-build        ## Core services; migrations run on api start; the demo project loads from the welcome card
	docker compose up --build -d
	@echo "App: http://localhost:3000 (also :8000)   API docs: http://localhost:8000/docs   MCP: http://localhost:8765/mcp"
	@echo "MinIO console: http://localhost:9001   Admin URL: docker compose exec api cat /srv/data/admin_url.txt"

up-offline: web-build  ## Private deployment (spec 11.7): + Ollama, LLM_MODE=local
	LLM_MODE=local docker compose --profile offline up --build -d
	@echo "Pull the local models once: make ollama-pull"

ollama-pull:        ## Download the local model tags into the ollama container
	docker compose --profile offline exec ollama ollama pull $${LOCAL_MODEL_REASONING_TAG:-qwen2.5:14b-instruct}
	docker compose --profile offline exec ollama ollama pull $${LOCAL_MODEL_FAST_TAG:-llama3.1:8b-instruct}
	docker compose --profile offline exec ollama ollama pull $${LOCAL_MODEL_VISION_TAG:-qwen2.5vl:7b}

golden:             ## Prompt golden tests -> app/llm/prompts/golden_status.json (only passed versions can be pinned)
	cd backend && SCHEDULER=off $(PY) -m pytest -q tests/prompts

record-prompts:     ## Re-record golden responses from a real model (sends fixture text to the provider)
	$(PY) scripts/record_prompts.py --i-understand-this-sends-fixture-text-to-the-provider

calibrate:          ## Fit per-agent confidence calibrators -> reports/calibration.md
	cd backend && $(PY) -m app.ml.calibrate

down:
	docker compose down

rotate-admin-url:
	@$(PY) -c "import secrets; print('ADMIN_URL_TOKEN=' + secrets.token_urlsafe(32))"
	@echo "Put this in .env and restart; the old URL stops working."

geoip-update:       ## Download the local GeoIP database (DB-IP Lite, or MaxMind with MAXMIND_LICENSE_KEY)
	$(PY) scripts/geoip_update.py

worker:             ## Celery worker (needs CELERY_BROKER_URL / REDIS_URL)
	cd backend && celery -A app.conductor.tasks worker -l info

beat:               ## Celery beat (run with SCHEDULER=off on the API)
	cd backend && celery -A app.conductor.tasks beat -l info

eval-offline:       ## Full eval with outbound network blocked -> reports/offline_vs_cloud.md
	$(PY) scripts/eval_offline.py

audit:              ## Dependency vulnerability scan
	pip-audit -r backend/requirements.lock
	cd tools && npm audit
	cd web && npm audit

a11y:               ## axe-core accessibility scan of the main pages (needs Chrome + `cd tools && npm install`)
	cd backend && SCHEDULER=off $(PY) -m pytest -q tests/test_a11y.py

load:               ## 22-user load test against a running server on :8000
	locust -f loadtest/locustfile.py --headless -u 22 -r 11 -t 60s --host http://localhost:8000

web-install:        ## Next.js UI dependencies
	cd web && npm ci

web-build:          ## Build the Next.js UI to web/out (served by FastAPI at /; UI=legacy serves frontend/ instead)
	cd web && (test -d node_modules || npm ci) && npm run build

web-dev:            ## Next.js dev server on :3000, proxying /api to the API on :8000
	cd web && npm run dev
