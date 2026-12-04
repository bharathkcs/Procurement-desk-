"""Celery worker + beat (spec 5, 8.4). Used when CELERY_BROKER_URL is set (Redis).

  celery -A app.conductor.tasks worker -l info
  celery -A app.conductor.tasks beat -l info
"""
from __future__ import annotations

import os

from celery import Celery
from celery.schedules import crontab
from sqlalchemy.orm import sessionmaker

broker = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
celery = Celery("pdesk", broker=broker, backend=os.getenv("CELERY_RESULT_BACKEND", broker))
celery.conf.update(task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1, timezone="Asia/Kolkata",
                   beat_schedule={
                       "tick-every-minute": {"task": "app.conductor.tasks.tick", "schedule": 60.0},
                       "watch-poll": {"task": "app.conductor.tasks.watch_poll", "schedule": 60.0 * int(os.getenv("WATCH_POLL_MINUTES", "15"))},
                       "mail-poll": {"task": "app.conductor.tasks.mail_poll", "schedule": float(os.getenv("EMAIL_POLL_SECONDS", "120"))},
                       "daily-risk": {"task": "app.conductor.tasks.daily", "schedule": crontab(hour=6, minute=0)},
                       # hourly on Mondays; maybe_send_digests sends at 08:00 in each project's own time zone, once a week
                       "weekly-digest": {"task": "app.conductor.tasks.digest", "schedule": crontab(minute=0, day_of_week="mon")},
                   })


def _session():
    from app.db import get_engine
    return sessionmaker(get_engine(), expire_on_commit=False)()


@celery.task(name="app.conductor.tasks.dispatch_event", bind=True, max_retries=3, default_retry_delay=5)
def dispatch_event(self, event_id: str) -> str:
    from app.conductor.outbox import process
    with _session() as db:
        status = process(db, event_id)
        db.commit()                                     # events emitted by the handler are sent after this commit
    if status == "pending":                             # failed attempt, retry with backoff
        raise self.retry(countdown=5 * (2 ** self.request.retries))
    return status


@celery.task(name="app.conductor.tasks.tick")
def tick() -> dict:
    from app.conductor import workflow
    with _session() as db:
        return workflow.tick(db)


@celery.task(name="app.conductor.tasks.watch_poll")
def watch_poll() -> int:
    from app.conductor import workflow
    from app.models import Project
    with _session() as db:
        n = 0
        for p in db.query(Project).filter(Project.archived.is_(False)).all():
            if workflow.on_watch_poll(db, p):
                n += 1
        db.commit()
        return n


@celery.task(name="app.conductor.tasks.mail_poll")
def mail_poll() -> None:
    from app.main import poll_mail
    with _session() as db:
        poll_mail(db)


@celery.task(name="app.conductor.tasks.daily")
def daily() -> int:
    from app.conductor import workflow
    with _session() as db:
        return workflow.daily_tick(db)


@celery.task(name="app.conductor.tasks.digest")
def digest() -> int:
    from app.conductor import workflow
    with _session() as db:
        return workflow.maybe_send_digests(db)
