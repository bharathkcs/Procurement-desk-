"""Accessibility (spec 19.1): axe-core on the main pages, light and dark; no serious or critical violations."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from app.config import REPO_ROOT

CHROME = shutil.which("google-chrome") or shutil.which("chromium")
AXE = REPO_ROOT / "tools/node_modules/axe-core/axe.min.js"
pytestmark = pytest.mark.skipif(not (CHROME and AXE.exists()), reason="needs Chrome and `npm install` in tools/")


@pytest.fixture(scope="module")
def server():
    tmp = tempfile.mkdtemp()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp}/a.db", "STORAGE_DIR": f"{tmp}/s", "OUTBOX_DIR": f"{tmp}/o", "SCHEDULER": "off"}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2.5)
    yield f"http://127.0.0.1:{port}"
    p.kill()


def _scan(pg):
    pg.add_script_tag(content=AXE.read_text())
    res = pg.evaluate("async () => (await axe.run(document, {resultTypes: ['violations']})).violations")
    return [{"id": v["id"], "impact": v["impact"], "nodes": [n["target"] for n in v["nodes"]][:3]} for v in res if v["impact"] in ("serious", "critical")]


def test_main_pages_have_no_serious_violations(server):
    from playwright.sync_api import sync_playwright
    found = {}
    with sync_playwright() as pw:
        br = pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        for scheme in ("light", "dark"):
            ctx = br.new_context(color_scheme=scheme)
            pg = ctx.new_page()
            pg.goto(server)
            pg.wait_for_selector("#start")
            found[f"{scheme}:welcome"] = _scan(pg)
            if scheme == "light":
                pg.fill("input[name=name]", "Axe Tester"); pg.fill("input[name=email]", "axe@example.com"); pg.click("#start button")
                pg.wait_for_selector("#demo").click()
                pg.wait_for_selector("text=Needs you", timeout=30000)
            else:
                pg.request.post(server + "/api/v1/identify", data={"name": "Axe Tester", "email": "axe@example.com"})
                pg.goto(server)
                pg.wait_for_selector("text=Needs you", timeout=30000)
            found[f"{scheme}:home"] = _scan(pg)
            for route, marker in [("packages/", "RFQ"), ("items/", "Late chance"), ("alerts/", "Watch events"), ("agents/", "Activity"),
                                  ("ask/", "Question"), ("settings/", "Integrations")]:
                pg.goto(server + "/" + route); pg.wait_for_selector(f"text={marker}"); pg.wait_for_timeout(300)
                found[f"{scheme}:{route}"] = _scan(pg)
            pg.goto(server + "/packages/"); pg.click("a[href^='/package/']"); pg.wait_for_selector("text=Leveled comparison")
            found[f"{scheme}:package"] = _scan(pg)
            pg.goto(server + "/items/"); pg.click("a:has-text('SWG-01') >> nth=0"); pg.wait_for_selector("text=Delivery risk")
            found[f"{scheme}:item"] = _scan(pg)
            ctx.close()
        br.close()
    bad = {k: v for k, v in found.items() if v}
    (Path(tempfile.gettempdir()) / "axe_report.json").write_text(json.dumps(bad, indent=1))
    assert not bad, json.dumps(bad, indent=1)
