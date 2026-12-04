"""REST end to end: UJ-01, UJ-02 data, demo flow, A3/A4 through the conductor, uploads."""
import json

import pytest
from fastapi.testclient import TestClient

from app.config import REPO_ROOT
from app.conductor import events
from app.main import app

KEY = json.loads((REPO_ROOT / "sample_docs/answer_key.json").read_text())


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        r = c.post("/api/v1/identify", json={"name": "Priya", "email": "Priya@Example.com"})
        assert r.status_code == 200
        yield c


@pytest.fixture(scope="module")
def project(client):
    r = client.post("/api/v1/projects/demo")
    assert r.status_code == 200
    return r.json()


def test_identity_validation_and_cookie():
    with TestClient(app) as c:
        assert c.post("/api/v1/identify", json={"name": "P", "email": "a@b.co"}).status_code == 422          # AC-01.1 name
        assert c.post("/api/v1/identify", json={"name": "Priya", "email": "nope"}).status_code == 422        # AC-01.1 email
        assert c.get("/api/v1/me").status_code == 401
        c.cookies.set("pd_uid", "forged")
        assert c.get("/api/v1/me").status_code == 401


def test_same_email_same_user(client):
    me = client.get("/api/v1/me").json()
    with TestClient(app) as other:
        again = other.post("/api/v1/identify", json={"name": "Priya", "email": "priya@example.com"}).json()
    assert again["id"] == me["id"] and me["email"] == "priya@example.com"                                       # BR-01


def test_welcome_notice_and_no_password_field():
    with TestClient(app) as c:
        w = c.get("/api/v1/public/welcome").json()
        assert w["notice"] and w["privacy_url"]                                                                # AC-01.4
        assert "password" not in c.get("/").text.lower()                                                       # AC-01.3


def test_demo_contents(client, project):
    items = {i["code"]: i for i in client.get(f"/api/v1/projects/{project['id']}/items").json()}
    assert set(items) == {"SWG-01", "CH-03", "GEN-02", "TX-02"}
    assert items["TX-02"]["date_needed"] and items["TX-02"]["risk"] is None                                   # AC-02.1
    assert items["SWG-01"]["risk"]["p_late"] >= 0.5                                                           # answer-key scenario
    pk = client.get(f"/api/v1/projects/{project['id']}/packages").json()[0]
    assert pk["rfq_ref"] == "RFQ-SWG-01" and pk["status"] == "awaiting_award"                                  # BR-02, UJ-06


def test_leveling_matches_answer_key(client, project):
    pk = client.get(f"/api/v1/projects/{project['id']}/packages").json()[0]
    env = client.get(f"/api/v1/packages/{pk['id']}/leveling").json()
    got = {v["vendor"]: v["leveled_total"] for v in env["result"]["vendors"]}
    assert got == {n: k["leveled_inr"] for n, k in KEY["bid_leveling"]["vendors"].items()}                     # AC-08.1
    assert env["result"]["recommended"]["vendor"] == KEY["bid_leveling"]["recommended"]
    assert env["result"]["suspicious_content"][0]["page"] == 3                                                 # AC-08.2
    trust = {v["vendor"]: v["trust_label"] for v in env["result"]["vendors"]}
    assert trust["Vendor C Power Systems (synthetic)"] == "VERIFIED"


def test_submittal_through_api(client, project):
    it = next(i for i in client.get(f"/api/v1/projects/{project['id']}/items").json() if i["code"] == "SWG-01")
    detail = client.get(f"/api/v1/items/{it['id']}").json()
    r = detail["submittal"]["result"]
    assert r["overall"] == "REVISE_AND_RESUBMIT" and (r["counts"]["DEVIATES"], r["counts"]["MISSING"]) == (2, 1)   # AC-09.1
    assert detail["lead_time"]["result"]["release_date_basis"].startswith("projected")


def test_wrong_kind_and_upload_checks(client, project):
    docs = {d["filename"]: d["id"] for d in client.get(f"/api/v1/projects/{project['id']}/documents").json()}
    r = client.post("/api/v1/agents/a4/check", json={"project_id": project["id"], "item_code": "SWG-01",
                                                     "spec_document_id": docs["bid_vendor_A.pdf"], "submittal_document_id": docs["submittal_vendor_C.pdf"]})
    assert r.status_code == 422
    r = client.post(f"/api/v1/projects/{project['id']}/documents", data={"kind": "bid", "package_code": "SWG-01"},
                    files={"file": ("evil.pdf", b"MZ\x90\x00 not a pdf", "application/pdf")})
    assert r.status_code == 415                                                                                # AC-04.1
    data = (REPO_ROOT / "sample_docs/bid_vendor_A.pdf").read_bytes()
    r = client.post(f"/api/v1/projects/{project['id']}/documents", data={"kind": "bid", "package_code": "SWG-01"},
                    files={"file": ("bid_vendor_A.pdf", data, "application/pdf")})
    assert r.status_code == 200 and r.json()["suspicious_content"][0]["page"] == 3
    docs = client.get(f"/api/v1/projects/{project['id']}/documents").json()
    assert len([d for d in docs if d["filename"] == "bid_vendor_A.pdf"]) == 1                                   # de-duplicated


def test_highlight_and_page_image(client, project):
    d = client.get(f"/api/v1/documents/by-name/{project['id']}/bid_vendor_B.pdf").json()
    h = client.get(f"/api/v1/documents/{d['id']}/highlight?page=2&line_start=5").json()
    assert "Rs 18,00,000" in h["boxes"][0]["text"] and len(h["boxes"][0]["bbox"]) == 4
    png = client.get(f"/api/v1/documents/{d['id']}/page/2.png")
    assert png.status_code == 200 and png.content[:4] == b"\x89PNG"


def test_other_users_cannot_see_project(project):
    with TestClient(app) as other:
        other.post("/api/v1/identify", json={"name": "Someone Else", "email": "else@example.com"})
        assert other.get(f"/api/v1/projects/{project['id']}/items").status_code == 404


def test_problem_json_errors(client):
    r = client.get("/api/v1/projects/does-not-exist")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/problem+json") and r.json()["title"]


def test_events_published(project):
    assert any(e["type"] == "run.finished" for e in events._recent)
