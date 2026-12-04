"""Notification service (BR-40 routing targets). Email via SMTP, SMS/WhatsApp/voice via
Twilio REST when configured; otherwise every message is written to the outbox
(data/outbox/*.json) so nothing is silently dropped and tests can assert on it."""
from __future__ import annotations

import json
import os
import smtplib
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

import httpx

from app.config import REPO_ROOT

OUTBOX = Path(os.getenv("OUTBOX_DIR", str(REPO_ROOT / "data" / "outbox")))


def _outbox(channel: str, payload: dict) -> dict:
    OUTBOX.mkdir(parents=True, exist_ok=True)
    rec = {"id": uuid.uuid4().hex, "channel": channel, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "delivery": "outbox", **payload}
    (OUTBOX / f"{rec['at'].replace(':', '')}_{channel}_{rec['id'][:8]}.json").write_text(json.dumps(rec, indent=2))
    return rec


def send_email(to: str, subject: str, body: str) -> dict:
    host = os.getenv("SMTP_HOST")
    if not host:
        return _outbox("email", {"to": to, "subject": subject, "body": body})
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = os.getenv("SMTP_FROM", "procurement-desk@localhost"), to, subject
    msg.set_content(body)
    with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=20) as s:
        if os.getenv("SMTP_STARTTLS", "true").lower() == "true":
            s.starttls()
        if os.getenv("SMTP_USER"):
            s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD", ""))
        s.send_message(msg)
    return {"channel": "email", "delivery": "smtp", "to": to, "subject": subject}


def _twilio(path: str, data: dict) -> dict:
    sid, tok = os.getenv("TWILIO_ACCOUNT_SID"), os.getenv("TWILIO_AUTH_TOKEN")
    r = httpx.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/{path}", data=data, auth=(sid, tok), timeout=20)
    r.raise_for_status()
    return r.json()


def send_sms(to: str, text: str, whatsapp: bool = False) -> dict:
    if not (os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_FROM_NUMBER")):
        return _outbox("whatsapp" if whatsapp else "sms", {"to": to, "text": text})
    pre = "whatsapp:" if whatsapp else ""
    _twilio("Messages.json", {"To": pre + to, "From": pre + os.getenv("TWILIO_FROM_NUMBER"), "Body": text})
    return {"channel": "sms", "delivery": "twilio", "to": to}


def place_call(to: str, text: str) -> dict:
    if not (os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_FROM_NUMBER")):
        return _outbox("voice", {"to": to, "text": text})
    twiml = f"<Response><Say>{text}</Say></Response>"
    _twilio("Calls.json", {"To": to, "From": os.getenv("TWILIO_FROM_NUMBER"), "Twiml": twiml})
    return {"channel": "voice", "delivery": "twilio", "to": to}
