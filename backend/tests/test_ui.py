"""UI happy paths in a real browser (spec 19.1 UI level): UJ-01, UJ-08 (comparison + PDF highlight + award), UJ-09, UJ-10
(what-if), UJ-11, dark mode, keyboard Escape. Skipped when no Chrome/Chromium is installed."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import pytest

CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
pytestmark = pytest.mark.skipif(not CHROME, reason="no Chrome/Chromium available")


@pytest.fixture(scope="module")
def server():
    tmp = tempfile.mkdtemp()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp}/ui.db", "STORAGE_DIR": f"{tmp}/s", "OUTBOX_DIR": f"{tmp}/o", "SCHEDULER": "off"}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.2)
    yield f"http://127.0.0.1:{port}"
    p.kill()


def test_main_journeys(server):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        br = pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        pg = br.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(server)
        assert pg.locator("input[type=password]").count() == 0                       # AC-01.3
        pg.fill("input[name=name]", "P")
        pg.fill("input[name=email]", "p@example.com")
        pg.click("#start button")
        assert pg.eval_on_selector("input[name=name]", "e => !e.validity.valid && e.validationMessage.length > 0")   # AC-01.1 inline error
        pg.fill("input[name=name]", "Priya")
        pg.click("#start button")
        pg.wait_for_selector("#demo").click()
        pg.wait_for_selector("text=Needs you", timeout=20000)
        pg.reload()                                                                  # AC-01.2 straight to the dashboard
        pg.wait_for_selector("text=Needs you")
        pg.click("a.btn:has-text('Review')")
        pg.wait_for_selector("text=Leveled comparison")
        assert pg.locator("tr.total").inner_text().count("INR 4.20 Cr") == 2 and "INR 4.00 Cr" in pg.locator("tr.total").inner_text()
        pg.click("td[data-src] >> nth=1")                                            # quoted price cell -> PDF at the line
        pg.wait_for_selector("#pg .hl")
        pg.keyboard.press("Escape")
        assert pg.locator("#drawer").is_hidden()
        pg.click("#confirm-award")
        pg.wait_for_selector("text=Awarded to", timeout=10000)
        pg.fill("input[aria-label='Ask a question']", "Why not Vendor B?")         # UJ-12 global Ask why
        pg.press("input[aria-label='Ask a question']", "Enter")
        pg.wait_for_selector("#drawer .answer", timeout=20000)
        assert pg.locator("#drawer .cite").count() > 0
        pg.keyboard.press("Escape")
        pg.goto(server + "/items/")
        pg.click("a:has-text('SWG-01') >> nth=0")
        pg.wait_for_selector("text=REVISE AND RESUBMIT")                             # UJ-09
        pg.check("[data-wi='expedite_fabrication']")
        pg.wait_for_selector("#wi-out:not(:empty)")                                  # UJ-10 what-if
        pg.goto(server + "/alerts/")
        pg.wait_for_selector("text=Severity 10")                                     # UJ-11
        pg.click("[data-ack] >> nth=0")
        pg.goto(server + "/settings/")
        pg.select_option("select[name=theme]", "dark")
        with pg.expect_response(lambda r: r.url.endswith("/api/v1/me") and r.request.method == "PATCH"):
            pg.click("#prof button")
        pg.wait_for_function("document.documentElement.dataset.theme === 'dark'")
        pg.wait_for_selector("select[name=language]")
        pg.select_option("select[name=language]", "ta")                           # Tamil
        with pg.expect_response(lambda r: r.url.endswith("/api/v1/me") and r.request.method == "PATCH"):
            pg.click("#prof button")
        pg.wait_for_selector("h1:has-text('அமைப்புகள்')", timeout=60000)
        assert "முகப்பு" in pg.inner_text("#nav-items")
        assert not errors, errors
        br.close()


def test_portal_page_renders_from_path_token(server):
    """/b/{token} serves the Next.js portal page; the token is read from the path (never a query string)."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        br = pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        pg = br.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        r = pg.goto(server + "/b/not-a-real-token")
        assert r.headers.get("referrer-policy") == "no-referrer"
        pg.wait_for_selector("text=This bid link is not valid")
        assert not errors, errors
        br.close()


def test_vendor_submits_bid_in_portal(server):
    """UJ-04 in the browser: invite link → form with scope checklist → receipt."""
    from datetime import datetime, timedelta, timezone
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        br = pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        ctx = br.new_context()
        rq = ctx.request
        assert rq.post(server + "/api/v1/identify", data={"name": "Buyer", "email": "buyer@example.com"}).ok
        pid = rq.post(server + "/api/v1/projects", data={"name": "Portal UI"}).json()["id"]
        pkg = rq.post(server + f"/api/v1/projects/{pid}/packages", data={"code": "SWG-09", "title": "LV switchgear", "category": "switchgear"}).json()
        dl = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        inv = rq.post(server + f"/api/v1/packages/{pkg['id']}/invites", data={"deadline": dl, "vendors": [{"name": "Vendor Z", "email": "z@vendor-z.example"}]}).json()
        link = inv[0]["link"]
        vendor = br.new_context().new_page()                                            # the vendor has no session
        errors = []
        vendor.on("pageerror", lambda e: errors.append(str(e)))
        vendor.goto(server + "/b/" + link.rsplit("/", 1)[1])
        vendor.wait_for_selector("text=Your bid")
        assert "left)" in vendor.inner_text("#cd")
        for k, v in {"legal_name": "Vendor Z Pvt Ltd", "contact_person": "Ravi", "phone": "+91 90000 00000", "total_price": "1000000",
                     "delivery_weeks": "20", "validity_days": "30"}.items():
            vendor.fill(f"input[name={k}]", v)
        sel = vendor.locator("[data-scope]")
        if sel.count():
            sel.first.select_option("priced_separately")
            vendor.fill("[data-amt] >> nth=0", "50000")
        vendor.click("#bid button")
        vendor.wait_for_selector("text=Bid received")
        assert "RCPT-SWG-09" in vendor.inner_text("body")
        assert not errors, errors
        br.close()
