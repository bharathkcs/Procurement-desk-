"""UJ-14 / 14.1: an MCP client lists the tools and calls them; envelopes come back; disabled agent -> status disabled."""
import json

import anyio
import pytest
from fastapi.testclient import TestClient
from mcp import Client

from app import runtime_config
from app.main import app
from app.mcp_server import mcp


@pytest.fixture(scope="module")
def project_id():
    with TestClient(app) as c:
        c.post("/api/v1/identify", json={"name": "Mcp Tester", "email": "mcp@example.com"})
        return c.post("/api/v1/projects/demo").json()["id"]


async def _call(tool, args):
    async with Client(mcp) as s:
        tools = {t.name for t in (await s.list_tools()).tools}
        r = await s.call_tool(tool, args)
        txt = r.content[0].text if r.content else None
        if txt and txt.lstrip().startswith("["):
            return tools, json.loads(txt), r
        return tools, (r.structured_content or {}).get("result", json.loads(txt) if txt else None) if getattr(r, "structured_content", None) and "result" in (r.structured_content or {}) else (json.loads(txt) if txt else None), r


def test_tool_list_and_level_bids(project_id):
    tools, out, _ = anyio.run(_call, "level_bids", {"project_id": project_id, "package_code": "SWG-01"})
    assert {"list_packages", "list_bids", "create_bid_invites", "assess_vendor", "level_bids", "check_submittal", "predict_lead_time",
            "get_watch_events", "get_route_alerts", "assess_delivery_risk", "find_alternatives", "get_item_passport", "ask_why"} <= tools
    assert out["agent"] == "A3_bid_leveling" and out["result"]["recommended"]["vendor"].startswith("Vendor C")


def test_risk_what_if_and_ask(project_id):
    _, out, _ = anyio.run(_call, "assess_delivery_risk", {"project_id": project_id, "item_code": "CH-03", "what_if": {"ship_mode": "air"}})
    assert out["agent"] == "A7_delivery_risk" and out["result"]["what_if"] == {"ship_mode": "air"}
    _, out, _ = anyio.run(_call, "ask_why", {"project_id": project_id, "question": "What is Vendor D's price?"})
    assert out["abstain"] is True


def test_disabled_agent_returns_disabled(project_id):
    from sqlalchemy.orm import sessionmaker

    from app.db import get_engine
    with sessionmaker(get_engine())() as db:
        runtime_config.set_value(db, "agents.A7.mode", "disabled", "test")
        db.commit()
    try:
        _, out, _ = anyio.run(_call, "assess_delivery_risk", {"project_id": project_id, "item_code": "SWG-01"})
        assert out["status"] == "disabled"
    finally:
        with sessionmaker(get_engine())() as db:
            runtime_config.set_value(db, "agents.A7.mode", "enabled", "test")
            db.commit()


def test_mcp_envelope_equals_rest(project_id):
    """AC-14.1: the MCP tool returns the same envelope as the REST API for the same call."""
    _, mcp_env, _ = anyio.run(_call, "level_bids", {"project_id": project_id, "package_code": "SWG-01"})
    with TestClient(app) as c:
        c.post("/api/v1/identify", json={"name": "Mcp Tester", "email": "mcp@example.com"})
        pk = next(p for p in c.get(f"/api/v1/projects/{project_id}/packages").json() if p["code"] == "SWG-01")
        rest_env = c.get(f"/api/v1/packages/{pk['id']}/leveling").json()
    assert mcp_env == rest_env
