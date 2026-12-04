"""External connections against local mocks: SMTP server, Twilio, NewsAPI, GDELT, Open-Meteo, clamd, Gmail/Outlook OAuth + polling, GeoIP."""
import email
import json
import os
import socket
import socketserver
import threading
import time
from email.message import EmailMessage

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.config import REPO_ROOT

PDF = (REPO_ROOT / "sample_docs/bid_vendor_C.pdf").read_bytes()


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_smtp_delivery(monkeypatch):
    from aiosmtpd.controller import Controller
    got = []

    class H:
        async def handle_DATA(self, server, session, envelope):
            got.append(envelope)
            return "250 OK"
    port = _port()
    ctl = Controller(H(), hostname="127.0.0.1", port=port)
    ctl.start()
    try:
        monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("SMTP_PORT", str(port))
        monkeypatch.setenv("SMTP_STARTTLS", "false")
        from app.notify import service
        out = service.send_email("vendor@example.com", "Request for quotation RFQ-SWG-01", "Hello")
        assert out["delivery"] == "smtp"
        time.sleep(0.2)
        msg = email.message_from_bytes(got[0].content)
        assert got[0].rcpt_tos == ["vendor@example.com"] and msg["Subject"] == "Request for quotation RFQ-SWG-01"
    finally:
        ctl.stop()


@respx.mock
def test_twilio_sms_and_call(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC123")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "tok")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+15550001111")
    sms = respx.post("https://api.twilio.com/2010-04-01/Accounts/AC123/Messages.json").mock(return_value=httpx.Response(201, json={"sid": "SM1"}))
    call = respx.post("https://api.twilio.com/2010-04-01/Accounts/AC123/Calls.json").mock(return_value=httpx.Response(201, json={"sid": "CA1"}))
    from app.notify import service
    assert service.send_sms("+919800000000", "Severity 10: Hormuz closed")["delivery"] == "twilio"
    assert service.send_sms("+919800000000", "x", whatsapp=True)["delivery"] == "twilio"
    assert service.place_call("+919800000000", "Severity 10")["delivery"] == "twilio"
    body = sms.calls[0].request.content.decode()
    assert "To=%2B919800000000" in body and "Body=Severity+10" in body
    assert "whatsapp%3A" in sms.calls[1].request.content.decode()
    assert "Twiml=" in call.calls[0].request.content.decode()
    assert sms.calls[0].request.headers["authorization"].startswith("Basic ")


@respx.mock
def test_news_providers_feed_global_watch(monkeypatch):
    monkeypatch.setenv("NEWSAPI_KEY", "k")
    from app.agents.a6_global_watch.agent import GlobalWatchAgent
    from app.agents.a6_global_watch.providers import GDELTProvider, NewsAPIProvider
    na = respx.get("https://newsapi.org/v2/everything").mock(return_value=httpx.Response(200, json={"articles": [
        {"url": "https://a.example.com/1", "title": "Strait of Hormuz closed to shipping", "description": "All transits halted.",
         "publishedAt": "2026-12-04T01:00:00Z", "source": {"name": "A"}}]}))
    gd = respx.get("https://api.gdeltproject.org/api/v2/doc/doc").mock(return_value=httpx.Response(200, json={"articles": [
        {"url": "https://b.example.org/2", "title": "Hormuz shut, tankers wait", "seendate": "20261204T011000Z", "domain": "b.example.org"}]}))
    arts = NewsAPIProvider().fetch(["Hormuz"], __import__("datetime").datetime(2026, 12, 4)) + GDELTProvider().fetch(["Hormuz"], None)
    assert na.calls[0].request.headers["x-api-key"] == "k" and "Hormuz" in na.calls[0].request.url.params["q"]
    assert gd.calls[0].request.url.params["mode"] == "ArtList"
    ev = GlobalWatchAgent().run(arts, [{"code": "TX-02", "route": ["Strait of Hormuz"]}]).result["events"][0]
    assert ev["severity_final"] == 10 and ev["sources_count"] == 2 and ev["affected_items"] == ["TX-02"]


@respx.mock
def test_open_meteo_thresholds():
    from app.agents.a6_global_watch.providers import OpenMeteoProvider
    pt = {"name": "Chennai Port", "lat": 13.1, "lon": 80.3}
    route = respx.get("https://api.open-meteo.com/v1/forecast")
    route.mock(return_value=httpx.Response(200, json={"hourly": {"wind_gusts_10m": [40, 130, 60]}}))
    e = OpenMeteoProvider().events_for(pt)
    assert e[0]["forecast_severity"] == 8 and "130 km/h" in e[0]["title"]
    route.mock(return_value=httpx.Response(200, json={"hourly": {"wind_gusts_10m": [40, 60]}}))
    assert OpenMeteoProvider().events_for(pt) == []


def test_clamd_protocol(monkeypatch):
    class Clamd(socketserver.BaseRequestHandler):
        def handle(self):
            data = b""
            while not data.endswith(b"\x00\x00\x00\x00"):
                chunk = self.request.recv(65536)
                if not chunk:
                    break
                data += chunk
            self.request.sendall(b"stream: Win.Test.Fake FOUND\0" if b"MALWARE" in data else b"stream: OK\0")
    srv = socketserver.TCPServer(("127.0.0.1", 0), Clamd)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("CLAMAV_HOST", "127.0.0.1")
    monkeypatch.setenv("CLAMAV_PORT", str(srv.server_address[1]))
    from app.agents.a1_intake.files import UploadRejected, check_files, clamav_scan
    assert clamav_scan(PDF) is None
    with pytest.raises(UploadRejected, match="Win.Test.Fake"):
        check_files([("x.pdf", b"%PDF-1.4 MALWARE")])
    srv.shutdown()


def _rfc822(subject, sender, body, att=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, "bids@buyer.example", subject
    m.set_content(body)
    if att:
        m.add_attachment(att, maintype="application", subtype="pdf", filename="offer.pdf")
    return m.as_bytes()


@respx.mock
def test_gmail_oauth_and_polling(monkeypatch):
    import base64
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "http://testserver/api/v1/integrations/gmail/callback")
    from app.agents.a1_intake import oauth
    tokens = respx.post("https://oauth2.googleapis.com/token").mock(side_effect=[
        httpx.Response(200, json={"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600, "scope": "https://www.googleapis.com/auth/gmail.readonly"}),
        httpx.Response(200, json={"access_token": "at-2", "expires_in": 3600})])
    raw = base64.urlsafe_b64encode(_rfc822("Our bid RFQ-SWG-01", "tenders@vendor-c.example", "Bid attached.", PDF)).decode()
    respx.get("https://gmail.googleapis.com/gmail/v1/users/me/messages").mock(return_value=httpx.Response(200, json={"messages": [{"id": "g1"}]}))
    getmsg = respx.get("https://gmail.googleapis.com/gmail/v1/users/me/messages/g1").mock(return_value=httpx.Response(200, json={"raw": raw, "historyId": "900"}))
    from app.main import app, poll_mailboxes
    with TestClient(app) as c:
        c.post("/api/v1/identify", json={"name": "Mail User", "email": "mail@example.com"})
        pid = c.post("/api/v1/projects", json={"name": "Mail project"}).json()["id"]
        pk = c.post(f"/api/v1/projects/{pid}/packages", json={"code": "SWG-01", "title": "Switchgear"}).json()
        c.post(f"/api/v1/packages/{pk['id']}/invites", json={"deadline": "2030-01-01T00:00:00Z", "vendors": [{"name": "Vendor C", "email": "tenders@vendor-c.example"}]})
        url = c.get("/api/v1/integrations/gmail/connect").json()["authorize_url"]
        assert "gmail.readonly" in url and "state=" in url
        state = httpx.URL(url).params["state"]
        assert c.get("/api/v1/integrations/gmail/callback", params={"code": "c0", "state": "forged"}, follow_redirects=False).status_code == 400
        r = c.get("/api/v1/integrations/gmail/callback", params={"code": "c1", "state": state}, follow_redirects=False)
        assert r.status_code == 303
        assert c.get("/api/v1/integrations").json()["email"]["gmail"]["connected"]
        from sqlalchemy.orm import sessionmaker

        from app.db import get_engine
        from app.models import Integration
        with sessionmaker(get_engine())() as db:
            integ = db.query(Integration).filter(Integration.provider == "gmail").one()
            assert "at-1" not in json.dumps(integ.config)                          # encrypted at rest
            integ.config = {**integ.config, "expires_at": 0}                        # force refresh
            db.commit()
            assert poll_mailboxes(db) == 1
            assert getmsg.calls[0].request.headers["authorization"] == "Bearer at-2"   # refreshed token used
            assert tokens.calls[1].request.content.decode().count("grant_type=refresh_token") == 1
        bids = c.get(f"/api/v1/packages/{pk['id']}/bids").json()["bids"]
        assert bids and bids[0]["source"] == "email" and bids[0]["status"] == "sealed"


@respx.mock
def test_outlook_delta_polling():
    from app.agents.a1_intake.mail_providers import GraphProvider
    base = "https://graph.microsoft.com/v1.0/me"
    respx.get(f"{base}/mailFolders/inbox/messages/delta").mock(return_value=httpx.Response(200, json={
        "value": [{"id": "m1"}], "@odata.deltaLink": f"{base}/mailFolders/inbox/messages/delta?token=abc"}))
    respx.get(f"{base}/messages/m1/$value").mock(return_value=httpx.Response(200, content=_rfc822("Quote", "a@b.example", "Price INR 45,00,000")))
    msgs, nxt = GraphProvider("tok").fetch_since(None)
    assert msgs[0]["subject"] == "Quote" and "45,00,000" in msgs[0]["body"] and nxt.endswith("token=abc")


def test_rfc822_parsing():
    from app.agents.a1_intake.mail_providers import _parse_rfc822
    m = _parse_rfc822(_rfc822("Bid RFQ-TX-02", "Vendor T <q@vendor-t.example>", "See attached", PDF), "imap:7")
    assert m["sender"] == "q@vendor-t.example" and m["attachments"][0][0] == "offer.pdf" and m["attachments"][0][1][:5] == b"%PDF-"


def test_geoip_lookup(tmp_path, monkeypatch):
    """AC-AD-08 (location part): a local GeoIP database resolves test IPs to country and city."""
    from mmdb_writer import MMDBWriter
    from netaddr import IPSet
    w = MMDBWriter(ip_version=4, database_type="GeoLite2-City")
    w.insert_network(IPSet(["203.0.113.0/24"]), {"country": {"names": {"en": "India"}, "iso_code": "IN"}, "city": {"names": {"en": "Chennai"}}})
    w.insert_network(IPSet(["198.51.100.0/24"]), {"country": {"names": {"en": "India"}, "iso_code": "IN"}, "city": {"names": {"en": "Pune"}}})
    db = tmp_path / "test-city.mmdb"
    w.to_db_file(str(db))
    monkeypatch.setenv("GEOIP_DB_PATH", str(db))
    from app import analytics
    analytics._geo_reader.cache_clear()
    try:
        assert analytics.geo("203.0.113.9") == {"country": "India", "city": "Chennai"}
        assert analytics.geo("198.51.100.20") == {"country": "India", "city": "Pune"}
        assert analytics.geo("192.0.2.1") == {"country": None, "city": None}
    finally:
        analytics._geo_reader.cache_clear()
