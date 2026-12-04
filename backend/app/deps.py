"""Lightweight identity (UJ-01, BR-01): signed HTTP-only cookie, no password.
The cookie carries the user's session epoch, so an admin 'sign out' invalidates it."""
from __future__ import annotations

from fastapi import Cookie, Depends, HTTPException
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session
from app.models import User, now

COOKIE = "pd_uid"
MAX_AGE = 180 * 24 * 3600


def _signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().session_secret, salt="pd_uid")


def sign_uid(uid: str, epoch: int = 0) -> str:
    return _signer().dumps(f"{uid}:{epoch}")


def current_user(pd_uid: str | None = Cookie(default=None), db: Session = Depends(get_session)) -> User:
    if not pd_uid:
        raise HTTPException(401, "Please enter your name and email to start.")
    try:
        uid, _, epoch = _signer().loads(pd_uid, max_age=MAX_AGE).partition(":")
    except BadSignature:
        raise HTTPException(401, "Your session is not valid. Please start again.")
    user = db.get(User, uid)
    if user is None or user.status == "deleted" or str(user.session_epoch) != (epoch or "0"):
        raise HTTPException(401, "Your session is not valid. Please start again.")
    if user.status == "blocked":
        raise HTTPException(403, "Access paused, contact your administrator.")
    user.last_seen_at = now()
    db.commit()
    return user
