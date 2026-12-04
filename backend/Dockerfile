# Run `make web-build` first: the Next.js UI is a static export (web/out) served by FastAPI.
# Production: python:3.12-slim + Tesseract (OCR). Local/offline: --build-arg BASE_IMAGE=pdesk-base:local --build-arg SKIP_INSTALL=1
ARG BASE_IMAGE=python:3.12-slim
FROM ${BASE_IMAGE}
ARG SKIP_INSTALL=0
# WITH_EMBEDDINGS=1 adds sentence-transformers + torch for local bge-m3 / bge-reranker-v2-m3 (about 2 GB more)
ARG WITH_EMBEDDINGS=0
WORKDIR /srv
RUN mkdir -p /tmp /srv/data && chmod 1777 /tmp
COPY backend/requirements.lock backend/requirements-embeddings.lock backend/
RUN if [ "$SKIP_INSTALL" != "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng && rm -rf /var/lib/apt/lists/* && \
      pip install --no-cache-dir -r backend/requirements.lock && \
      if [ "$WITH_EMBEDDINGS" = "1" ]; then pip install --no-cache-dir -r backend/requirements-embeddings.lock ; fi ; fi
COPY backend backend
COPY config config
COPY datasets datasets
COPY sample_docs sample_docs
COPY frontend frontend
COPY web/out web/out
COPY models models
COPY data/mock_registry data/mock_registry
COPY data/demo_feed data/demo_feed
ENV PYTHONPATH=/srv/backend PYTHONUNBUFFERED=1
WORKDIR /srv/backend
HEALTHCHECK --interval=15s --timeout=5s --retries=5 CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/healthz')" || exit 1
CMD ["sh", "-c", "python3 -m alembic upgrade head && python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers"]
