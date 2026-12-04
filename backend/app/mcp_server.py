"""MCP server (spec 14.1, UJ-14): one tool per agent, same service layer as REST, every tool
returns the Section 8.1 envelope. A disabled agent's tool returns status "disabled" (AC-AD-03).

Run:  python -m app.mcp_server            (stdio, for local clients)
      python -m app.mcp_server --http     (streamable HTTP on :8765/mcp, bearer MCP_AUTH_TOKEN)"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime

try:                                       # mcp >= 2: FastMCP was renamed MCPServer
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:                        # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import runtime_config, services
from app.conductor import workflow
from app.db import get_engine, init_db
from app.models import AgentRun, Bid, Document, Invite, Item, Package, PassportEvent, Project, WatchEventRow
from app.rag.ask import ask as ask_service

mcp = _Server("procurement-desk")
Session = sessionmaker(get_engine(), expire_on_commit=False)


def _disabled(code: str, subject: str) -> dict:
    return {"agent": code, "agent_version": "-", "run_id": None, "subject": {"code": subject}, "status": "disabled",
            "summary": f"{runtime_config.AGENTS[code]} is switched off by the administrator.", "result": {}, "confidence": 0.0,
            "confidence_band": "low", "handoff_reason": "Agent disabled", "sources": [], "warnings": [], "run_meta": {}}


def _gate(db, code: str, subject: str) -> dict | None:
    return _disabled(code, subject) if runtime_config.agent_mode(db, code) in ("disabled", "paused") else None


def _project(db, project_id: str) -> Project:
    p = db.get(Project, project_id)
    if p is None:
        raise ValueError(f"Project {project_id} not found")
    return p


def _pkg(db, p, code) -> Package:
    k = db.scalar(select(Package).where(Package.project_id == p.id, Package.code == code))
    if k is None:
        raise ValueError(f"Package {code} not found")
    return k


def _item(db, p, code) -> Item:
    i = db.scalar(select(Item).where(Item.project_id == p.id, Item.code == code))
    if i is None:
        raise ValueError(f"Item {code} not found")
    return i


@mcp.tool()
def list_packages(project_id: str) -> list[dict]:
    """Packages with status and deadlines."""
    with Session() as db:
        p = _project(db, project_id)
        return [{"code": k.code, "rfq_ref": k.rfq_ref, "title": k.title, "status": k.status,
                 "deadline": k.deadline.isoformat() if k.deadline else None} for k in db.scalars(select(Package).where(Package.project_id == p.id))]


@mcp.tool()
def list_bids(project_id: str, package_code: str) -> dict:
    """A1 output: bids received and vendors not yet submitted. Sealed bids show only who and when."""
    with Session() as db:
        if (g := _gate(db, "A1", package_code)):
            return g
        p = _project(db, project_id)
        k = _pkg(db, p, package_code)
        bids = [{"vendor": b.vendor_name, "source": b.source, "version": b.version, "status": b.status, "received_at": b.received_at.isoformat()}
                for b in db.scalars(select(Bid).where(Bid.package_id == k.id))]
        done = {b["vendor"] for b in bids}
        return {"package_code": k.code, "deadline": k.deadline.isoformat() if k.deadline else None, "bids": bids,
                "not_yet_submitted": [i.vendor_name for i in db.scalars(select(Invite).where(Invite.package_id == k.id)) if i.vendor_name not in done]}


@mcp.tool()
def create_bid_invites(project_id: str, package_code: str, vendors: list[dict], deadline: str) -> dict:
    """Create invites (not sent: sending needs the UI). vendors = [{name, email}], deadline ISO 8601."""
    from app.agents.a1_intake.tokens import new_token
    with Session() as db:
        p = _project(db, project_id)
        k = _pkg(db, p, package_code)
        k.deadline, k.status = datetime.fromisoformat(deadline), "open"
        ids = []
        for v in vendors:
            _, h = new_token()
            inv = Invite(package_id=k.id, vendor_name=v["name"], email=v["email"].lower(), token_hash=h, expires_at=k.deadline)
            db.add(inv)
            db.flush()
            ids.append(inv.id)
        db.commit()
        return {"invite_ids": ids, "sent": False, "note": "Send the invitations from the package page."}


def _latest(db, p, prefix, key):
    r = workflow.latest_run(db, p.id, prefix, key)
    return r.envelope if r else None


@mcp.tool()
def assess_vendor(project_id: str, vendor_name: str) -> dict:
    """A2 output for a bidder (runs the checks if none exist)."""
    with Session() as db:
        if (g := _gate(db, "A2", vendor_name)):
            return g
        p = _project(db, project_id)
        env = _latest(db, p, "A2", f"vendor:{vendor_name}")
        if env is None:
            bid = db.scalar(select(Bid).join(Package, Bid.package_id == Package.id).where(Package.project_id == p.id, Bid.vendor_name == vendor_name,
                                                                                          Bid.status == "open"))
            if bid is None:
                raise ValueError("No opened bid for this vendor")
            workflow.run_a2_for_package(db, p, db.get(Package, bid.package_id), [bid], trigger="user")
            db.commit()
            env = _latest(db, p, "A2", f"vendor:{vendor_name}")
        return env


@mcp.tool()
def level_bids(project_id: str, package_code: str) -> dict:
    """A3 output: leveled comparison and recommendation (the award stays a human decision)."""
    with Session() as db:
        if (g := _gate(db, "A3", package_code)):
            return g
        p = _project(db, project_id)
        k = _pkg(db, p, package_code)
        env = _latest(db, p, "A3", f"package:{k.code}")
        if env is None:
            if k.unsealed_at is None:
                raise ValueError("Bids are sealed until the deadline")
            r = workflow.run_a3(db, p, k, trigger="user")
            db.commit()
            env = r.envelope if r else None
        return env or {"status": "insufficient_data", "summary": "At least two opened bids are needed."}


@mcp.tool()
def check_submittal(project_id: str, spec_document_id: str, submittal_document_id: str, item_code: str) -> dict:
    """A4 output: requirement-by-requirement verdicts decided by the rules engine."""
    with Session() as db:
        if (g := _gate(db, "A4", item_code)):
            return g
        p = _project(db, project_id)
        spec, sub = db.get(Document, spec_document_id), db.get(Document, submittal_document_id)
        if not spec or not sub or spec.project_id != p.id or sub.project_id != p.id:
            raise ValueError("Documents not found in this project")
        r = workflow.on_submittal_received(db, p, _item(db, p, item_code), spec, sub, trigger="user")
        db.commit()
        return r.envelope


@mcp.tool()
def predict_lead_time(project_id: str, item_code: str) -> dict:
    """A5 output: P10/P50/P90 weeks and dates with the method used (never a single date)."""
    with Session() as db:
        if (g := _gate(db, "A5", item_code)):
            return g
        p = _project(db, project_id)
        env = _latest(db, p, "A5", f"item:{item_code}")
        if env is None:
            r = workflow.on_lead_time_needed(db, p, _item(db, p, item_code), trigger="user")
            db.commit()
            env = r.envelope if r else {"status": "insufficient_data", "summary": "Set the item's category and vendor quote."}
        return env


@mcp.tool()
def get_watch_events(project_id: str, min_severity: int = 0, since: str | None = None, location: str | None = None) -> list[dict]:
    """A6 events stored in the system (with source URLs and times)."""
    with Session() as db:
        if (g := _gate(db, "A6", "watch")):
            return [g]
        _project(db, project_id)
        q = select(WatchEventRow).where(WatchEventRow.severity_final >= min_severity)
        if since:
            q = q.where(WatchEventRow.created_at >= datetime.fromisoformat(since))
        if location:
            q = q.where(WatchEventRow.location == location)
        return [r.data for r in db.scalars(q)]


@mcp.tool()
def get_route_alerts(project_id: str, item_code: str) -> list[dict]:
    """A6 events affecting the item's route."""
    return [e for e in get_watch_events(project_id) if item_code in e.get("affected_items", [])]


@mcp.tool()
def assess_delivery_risk(project_id: str, item_code: str, what_if: dict | None = None) -> dict:
    """A7 output: chance of missing required-on-site, drivers, actions. Optional what_if overrides
    (review_mode, expedite_pct, ship_mode, sea_base_days, avoid_locations)."""
    with Session() as db:
        if (g := _gate(db, "A7", item_code)):
            return g
        p = _project(db, project_id)
        it = _item(db, p, item_code)
        if what_if:
            env = workflow.on_risk_needed(db, p, it, what_if=what_if, trigger="user")
            return json.loads(env.model_dump_json()) if env else {"status": "insufficient_data"}
        env = _latest(db, p, "A7", f"item:{item_code}")
        if env is None:
            e = workflow.on_risk_needed(db, p, it, trigger="user")
            db.commit()
            env = json.loads(e.model_dump_json()) if e else {"status": "insufficient_data", "summary": "Lead time or required-on-site date missing."}
        return env


@mcp.tool()
def find_alternatives(project_id: str, item_code: str) -> dict:
    """A8 output: only products from the datasheet library, each with a requirement match table."""
    with Session() as db:
        if (g := _gate(db, "A8", item_code)):
            return g
        p = _project(db, project_id)
        env = _latest(db, p, "A8", f"item:{item_code}")
        if env is None:
            r = workflow.on_alternatives_needed(db, p, _item(db, p, item_code), trigger="user")
            db.commit()
            env = r.envelope if r else {"status": "insufficient_data", "summary": "The item's package has no spec."}
        return env


@mcp.tool()
def get_item_passport(project_id: str, item_code: str) -> list[dict]:
    """Ordered passport events for an item."""
    with Session() as db:
        p = _project(db, project_id)
        it = _item(db, p, item_code)
        evs = list(db.scalars(select(PassportEvent).where(PassportEvent.project_id == p.id,
                                                          (PassportEvent.item_id == it.id) | ((PassportEvent.package_id == it.package_id) & PassportEvent.item_id.is_(None)))))
        evs.sort(key=lambda e: e.created_at)
        return [{"at": e.created_at.isoformat(), "agent": e.agent, "event": e.event_type, "summary": e.summary} for e in evs]


@mcp.tool()
def ask_why(project_id: str, question: str, scope: dict | None = None) -> dict:
    """Verified answer with citations, or an abstention. Chat cannot change data."""
    with Session() as db:
        if not runtime_config.get(db, "features.ask_why"):
            return {"status": "disabled", "summary": "Ask why is switched off."}
        return ask_service(services.project_index(db, _project(db, project_id)), question, scope)


def main() -> None:
    from app.config import validate_startup
    validate_startup()
    init_db()
    if "--http" in sys.argv:
        token = os.getenv("MCP_AUTH_TOKEN")
        if not token:
            sys.exit("Set MCP_AUTH_TOKEN before starting the HTTP transport.")
        import uvicorn
        from starlette.middleware.base import BaseHTTPMiddleware
        from starlette.responses import JSONResponse
        app = mcp.streamable_http_app()

        class Bearer(BaseHTTPMiddleware):
            async def dispatch(self, request, call_next):
                if request.headers.get("authorization") != f"Bearer {token}":
                    return JSONResponse({"error": "unauthorized"}, status_code=401)
                return await call_next(request)
        app.add_middleware(Bearer)
        uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("MCP_PORT", "8765")))
    else:
        mcp.run()


if __name__ == "__main__":
    main()
