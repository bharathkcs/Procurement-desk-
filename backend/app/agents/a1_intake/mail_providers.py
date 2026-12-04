"""Mailbox polling adapters (UJ-05). Read-only scopes only (AC-05.1); nothing is ever sent
from the user's mailbox. Each provider returns new messages since a stored cursor.
Message dict: {provider_message_id, sender, subject, body, attachments:[(name, bytes)], received_at}."""
from __future__ import annotations

import base64
import email
import imaplib
from email.header import decode_header, make_header

import httpx

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
GRAPH_SCOPES = ["Mail.Read", "offline_access"]


def _parse_rfc822(raw: bytes, msg_id: str) -> dict:
    m = email.message_from_bytes(raw)
    body, atts = "", []
    for part in m.walk():
        if part.get_content_maintype() == "multipart":
            continue
        fn = part.get_filename()
        if fn:
            atts.append((str(make_header(decode_header(fn))), part.get_payload(decode=True) or b""))
        elif part.get_content_type() == "text/plain":
            body += (part.get_payload(decode=True) or b"").decode(part.get_content_charset() or "utf-8", "replace")
    return {"provider_message_id": msg_id, "sender": email.utils.parseaddr(m.get("From", ""))[1],
            "subject": str(make_header(decode_header(m.get("Subject", "")))), "body": body, "attachments": atts,
            "received_at": m.get("Date")}


class IMAPProvider:
    name = "imap"

    def __init__(self, host: str, user: str, password: str, folder: str = "INBOX", port: int = 993):
        self.host, self.user, self.password, self.folder, self.port = host, user, password, folder, port

    def fetch_since(self, last_uid: int) -> tuple[list[dict], int]:
        with imaplib.IMAP4_SSL(self.host, self.port) as c:
            c.login(self.user, self.password)
            c.select(self.folder, readonly=True)                    # read-only
            typ, data = c.uid("SEARCH", None, f"UID {last_uid + 1}:*")
            uids = [int(u) for u in (data[0] or b"").split() if int(u) > last_uid]
            out = []
            for uid in uids:
                typ, msg = c.uid("FETCH", str(uid), "(BODY.PEEK[])")    # PEEK: do not mark as read
                out.append(_parse_rfc822(msg[0][1], f"imap:{uid}"))
            return out, max(uids, default=last_uid)


class GmailProvider:
    name = "gmail"
    API = "https://gmail.googleapis.com/gmail/v1/users/me"

    def __init__(self, access_token: str):
        self.h = {"Authorization": f"Bearer {access_token}"}

    def fetch_since(self, history_id: str | None) -> tuple[list[dict], str | None]:
        if history_id:
            r = httpx.get(f"{self.API}/history", headers=self.h, params={"startHistoryId": history_id, "historyTypes": "messageAdded"}, timeout=20)
            r.raise_for_status()
            ids = [m["message"]["id"] for h in r.json().get("history", []) for m in h.get("messagesAdded", [])]
            new_hist = r.json().get("historyId", history_id)
        else:
            r = httpx.get(f"{self.API}/messages", headers=self.h, params={"q": "has:attachment newer_than:2d"}, timeout=20)
            r.raise_for_status()
            ids = [m["id"] for m in r.json().get("messages", [])]
            new_hist = None
        out = []
        for i in ids:
            raw = httpx.get(f"{self.API}/messages/{i}", headers=self.h, params={"format": "raw"}, timeout=20).json()
            out.append(_parse_rfc822(base64.urlsafe_b64decode(raw["raw"]), f"gmail:{i}"))
            new_hist = new_hist or raw.get("historyId")
        return out, new_hist


class GraphProvider:
    name = "outlook"

    def __init__(self, access_token: str, folder: str = "inbox"):
        self.h, self.folder = {"Authorization": f"Bearer {access_token}"}, folder

    def fetch_since(self, delta_link: str | None) -> tuple[list[dict], str | None]:
        url = delta_link or f"https://graph.microsoft.com/v1.0/me/mailFolders/{self.folder}/messages/delta"
        out, nxt = [], None
        while url:
            r = httpx.get(url, headers=self.h, timeout=20)
            r.raise_for_status()
            j = r.json()
            for m in j.get("value", []):
                mime = httpx.get(f"https://graph.microsoft.com/v1.0/me/messages/{m['id']}/$value", headers=self.h, timeout=20)
                out.append(_parse_rfc822(mime.content, f"graph:{m['id']}"))
            url, nxt = j.get("@odata.nextLink"), j.get("@odata.deltaLink", nxt)
        return out, nxt
