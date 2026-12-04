"""Celery app at the path named in spec 6.3 (`celery -A app.worker worker|beat`). The tasks and the beat
schedule live in app.conductor.tasks."""
from app.conductor.tasks import celery as app  # noqa: F401

celery = app
