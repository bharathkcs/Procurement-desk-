"""Conductor spec 8.3/8.4: normalised output tables, agent_runs metadata and idempotency, LangGraph package/item
graphs with a checkpointer (interrupt at the award, resume through POST /decisions, resume after a restart),
the remaining 8.4 events (SCHEDULE_UPDATED, PROJECT_FILES_UPLOADED, USER_CORRECTION, DAILY_TICK) and the
Monday digest (UJ-15)."""
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app import models as M
from app.conductor import graphs, workflow
from app.conductor.outbox import emit, process
from app.db import get_engine
from app.main import app

pytestmark = pytest.mark.skipif(not graphs.enabled(), reason="CONDUCTOR_GRAPHS=off")

Session = sessionmaker(get_engine(), expire_on_commit=False)


@pytest.fixture(scope="module")
def c():
    with TestClient(app) as c:
        assert c.post("/api/v1/identify", json={"name": "Conductor Tester", "email": "conductor@example.com"}).status_code == 200
        yield c


def _demo(c) -> dict:
    r = c.post("/api/v1/projects/demo")
    assert r.status_code == 200
    return r.json()


@pytest.fixture(scope="module")
def demo(c):
    return _demo(c)


def _count(db, model, *where) -> int:
    return db.scalar(select(func.count()).select_from(model).where(*where))


def _item(db, pid, code) -> M.Item:
    return db.scalar(select(M.Item).where(M.Item.project_id == pid, M.Item.code == code))


def _pkg(db, pid) -> M.Package:
    return db.scalar(select(M.Package).where(M.Package.project_id == pid))


def _award_decision(c, pid) -> dict:
    return next(d for d in c.get("/api/v1/decisions/pending", params={"project_id": pid}).json() if d["type"] == "award")


# ------------------------------------------------------------------ persistence (8.3 outputs -> normalised tables)
def test_demo_writes_normalised_tables(demo):
    pid = demo["id"]
    with Session() as db:
        runs = {r.agent[:2]: r for r in db.scalars(select(M.AgentRun).where(M.AgentRun.project_id == pid))}
        vendors = select(M.Vendor.id).where(M.Vendor.project_id == pid)
        assert _count(db, M.VendorAssessment, M.VendorAssessment.vendor_id.in_(vendors)) == 3                  # A2
        lv = db.scalar(select(M.LevelingRun).where(M.LevelingRun.run_id == runs["A3"].id))                     # A3
        assert lv is not None and _count(db, M.LevelingLine, M.LevelingLine.leveling_run_id == lv.id) > 0
        assert _count(db, M.Extraction, M.Extraction.run_id == runs["A3"].id) == 3                             # one per bid
        sr = db.scalar(select(M.SubmittalReview).where(M.SubmittalReview.run_id == runs["A4"].id))             # A4
        assert sr is not None and _count(db, M.RequirementCheck, M.RequirementCheck.review_id == sr.id) == 9
        items = select(M.Item.id).where(M.Item.project_id == pid)
        assert _count(db, M.LeadTimePrediction, M.LeadTimePrediction.item_id.in_(items)) >= 3                  # A5 (ok runs)
        assert _count(db, M.RiskRun, M.RiskRun.item_id.in_(items)) >= 2                                        # A7
        assert _count(db, M.AlternativeRow, M.AlternativeRow.item_id.in_(items)) >= 1                          # A8
        assert _count(db, M.RouteRow, M.RouteRow.item_id.in_(items)) >= 2                                      # imported items
        route = db.scalar(select(M.RouteRow).where(M.RouteRow.item_id == _item(db, pid, "SWG-01").id))
        codes = {c for leg in route.legs for c in leg["points"]}
        assert codes and all(db.get(M.GeoPoint, cd) is not None for cd in codes)                             # geo_points seeded
        assert _count(db, M.ItemAlias, M.ItemAlias.item_id.in_(items)) == 4                                   # record linker
        assert db.get(M.ProjectMember, (pid, demo["created_by"] if "created_by" in demo else
                                        db.get(M.Project, pid).created_by)).role == "owner"


def test_project_creation_adds_owner_member(c):
    p = c.post("/api/v1/projects", json={"name": "Members check", "site_city": "Pune"}).json()
    with Session() as db:
        proj = db.get(M.Project, p["id"])
        assert db.get(M.ProjectMember, (proj.id, proj.created_by)).role == "owner"


def test_agent_runs_metadata_and_steps(demo):
    with Session() as db:
        runs = list(db.scalars(select(M.AgentRun).where(M.AgentRun.project_id == demo["id"])))
        assert runs and all(r.ended_at is not None and r.models and r.steps for r in runs)
        assert all(r.tokens_in is not None and r.cost_usd is not None for r in runs)
        a5 = next(r for r in runs if r.agent.startswith("A5") and r.subject_key == "item:SWG-01")
        step = a5.steps[0]
        assert step["node"] == "lead_time" and step["thread"].startswith("item:") and step["start"] <= step["end"]
        assert a5.trigger_ref.startswith("item:")                                                              # graph thread
        a3 = next(r for r in runs if r.agent.startswith("A3"))
        assert a3.steps[0]["node"] == "level" and a3.trigger_ref.startswith("package:")


def test_activity_log_is_durable(demo):
    with Session() as db:
        steps = workflow.recent_steps(db, demo["id"], limit=500)
    nodes = {s["event"] for s in steps}
    assert {"unseal", "vendor_checks", "level", "submittal_review", "lead_time", "risk"} <= nodes
    assert any(s["event"] == "await_award" and s["outcome"] == "waiting_for_you" for s in steps)
    assert any(s["event"] == "SUBMITTAL_REVIEWED" and str(s["action"]).startswith("graph") for s in steps)   # audit row
    assert workflow.STEP_LOG[-500:]                                                                            # readers see DB rows


def test_event_reprocessing_is_idempotent(demo):
    with Session() as db:
        ev = db.scalar(select(M.OutboxEvent).where(M.OutboxEvent.project_id == demo["id"],
                                                   M.OutboxEvent.event == "WATCH_EVENT_CONFIRMED", M.OutboxEvent.status == "done"))
        assert ev is not None
        keyed = list(db.scalars(select(M.AgentRun).where(M.AgentRun.idempotency_key.like(f"{ev.id}:%"))))
        assert keyed and all(k.trigger_ref == ev.id for k in keyed)
        before = _count(db, M.AgentRun, M.AgentRun.project_id == demo["id"])
        ev.status = "pending"                                       # redelivered (e.g. a worker died after the commit)
        db.flush()
        assert process(db, ev.id) == "done"
        db.commit()
        assert _count(db, M.AgentRun, M.AgentRun.project_id == demo["id"]) == before                         # no second run
        assert process(db, ev.id) == "done"                                                                    # done: no-op


# ------------------------------------------------------------------ LangGraph: interrupt at the award, resume
def test_demo_waits_at_award(demo):
    with Session() as db:
        pkg = _pkg(db, demo["id"])
        waiting = graphs.pending_award(pkg)
    assert waiting["decision"] == "award" and waiting["package_code"] == "SWG-01" and waiting["recommended"]
    assert graphs.thread_state(f"package:{pkg.id}")["next"] == ["await_award"]


def test_award_resumes_graph_after_restart(c):
    p = _demo(c)
    d = _award_decision(c, p["id"])
    graphs.reset()                                                  # simulated restart: compiled graphs and saver dropped
    with Session() as db:
        pkg = _pkg(db, p["id"])
        assert graphs.pending_award(pkg) is not None                # state came back from the checkpoint file
        a5_before = _count(db, M.AgentRun, M.AgentRun.project_id == p["id"], M.AgentRun.agent.like("A5%"))
    r = c.post("/api/v1/decisions", json={"decision_id": d["id"], "chosen": d["subject"]["recommended"]})
    assert r.status_code == 200 and r.json()["status"] == "done"
    with Session() as db:
        pkg = _pkg(db, p["id"])
        assert pkg.status == "awarded" and pkg.awarded_vendor == d["subject"]["recommended"]
        assert graphs.thread_state(f"package:{pkg.id}")["next"] == []                                          # thread finished
        assert graphs.pending_award(pkg) is None
        assert _count(db, M.AgentRun, M.AgentRun.project_id == p["id"], M.AgentRun.agent.like("A5%")) > a5_before  # start_items
        stamps = list(db.scalars(select(M.PassportEvent).where(M.PassportEvent.package_id == pkg.id,
                                                               M.PassportEvent.event_type == "award_confirmed")))
        assert stamps and "Conductor Tester" in stamps[0].summary
        steps = workflow.recent_steps(db, p["id"], limit=500)
        assert any(s["event"] == "award" for s in steps) and any(s["event"] == "AWARD_CONFIRMED" for s in steps)


def test_choose_another_vendor_needs_reason(c):
    p = _demo(c)
    d = _award_decision(c, p["id"])
    other = "Vendor A Switchgear Pvt Ltd (synthetic)"
    assert other != d["subject"]["recommended"]
    r = c.post("/api/v1/decisions", json={"decision_id": d["id"], "chosen": other})
    assert r.status_code == 422
    with Session() as db:
        assert graphs.pending_award(_pkg(db, p["id"])) is not None                                             # still paused
    r = c.post("/api/v1/decisions", json={"decision_id": d["id"], "chosen": other, "reason": "Framework agreement in place"})
    assert r.status_code == 200
    with Session() as db:
        pkg = _pkg(db, p["id"])
        assert pkg.awarded_vendor == other and pkg.award_reason == "Framework agreement in place"
        dec = db.get(M.Decision, d["id"])
        assert dec.chosen == other and dec.reason == "Framework agreement in place" and dec.decided_by == "conductor@example.com"


def test_high_risk_award_needs_reason(c):
    p = _demo(c)
    d = _award_decision(c, p["id"])
    risky = "Vendor B Electricals (synthetic)"
    with Session() as db:
        v = db.scalar(select(M.Vendor).where(M.Vendor.project_id == p["id"], M.Vendor.name == risky))
        v.label = "HIGH_RISK"
        db.commit()
    r = c.post("/api/v1/decisions", json={"decision_id": d["id"], "chosen": risky, "reason": "  "})
    assert r.status_code == 422 and "high risk" in r.text.lower()                                             # BR-11
    r = c.post("/api/v1/decisions", json={"decision_id": d["id"], "chosen": risky, "reason": "Only vendor able to meet the date"})
    assert r.status_code == 200
    with Session() as db:
        assert _pkg(db, p["id"]).award_reason == "Only vendor able to meet the date"


def test_stale_vendor_checks_rerun_before_award(c):
    p = _demo(c)
    d = _award_decision(c, p["id"])
    rec = d["subject"]["recommended"]
    with Session() as db:
        v = db.scalar(select(M.Vendor).where(M.Vendor.project_id == p["id"], M.Vendor.name == rec))
        v.assessed_at = datetime.now(timezone.utc) - timedelta(days=45)
        db.commit()
        n = _count(db, M.AgentRun, M.AgentRun.project_id == p["id"], M.AgentRun.subject_key == f"vendor:{rec}")
    assert c.post("/api/v1/decisions", json={"decision_id": d["id"], "chosen": rec}).status_code == 200
    with Session() as db:
        assert _count(db, M.AgentRun, M.AgentRun.project_id == p["id"], M.AgentRun.subject_key == f"vendor:{rec}") == n + 1  # BR-12


def test_retry_policy_classification():
    from app.llm.router import LLMFailed
    assert graphs._retryable(ConnectionError("reset")) and graphs._retryable(TimeoutError())
    assert graphs._retryable(LLMFailed("provider down"))
    assert not graphs._retryable(ValueError("bad data"))                                                      # not retried


# ------------------------------------------------------------------ other 8.4 events
def test_schedule_updated_relinks_and_reruns_risk(demo):
    with Session() as db:
        proj = db.get(M.Project, demo["id"])
        it = _item(db, proj.id, "CH-03")
        n = _count(db, M.AgentRun, M.AgentRun.project_id == proj.id, M.AgentRun.subject_key == "item:CH-03", M.AgentRun.agent.like("A7%"))
        it.required_on_site = it.required_on_site - timedelta(days=30)
        ev = emit(db, "SCHEDULE_UPDATED", proj, item_id=it.id)
        db.commit()
        db.refresh(ev)
        assert ev.status == "done", ev.error
        assert _count(db, M.AgentRun, M.AgentRun.project_id == proj.id, M.AgentRun.subject_key == "item:CH-03",
                      M.AgentRun.agent.like("A7%")) == n + 1
        assert db.scalar(select(M.RouteRow).where(M.RouteRow.item_id == it.id)) is not None


def test_project_files_uploaded_event(demo):
    with Session() as db:
        proj = db.get(M.Project, demo["id"])
        ev = emit(db, "PROJECT_FILES_UPLOADED", proj, document_ids=[])
        db.commit()
        db.refresh(ev)
        assert ev.status == "done", ev.error
        assert _count(db, M.ItemAlias, M.ItemAlias.item_id.in_(select(M.Item.id).where(M.Item.project_id == proj.id))) == 4  # idempotent


def test_user_correction_reruns_downstream(c, demo):
    pid = demo["id"]
    with Session() as db:
        it = _item(db, pid, "CH-03")
        a5 = _count(db, M.AgentRun, M.AgentRun.project_id == pid, M.AgentRun.subject_key == "item:CH-03", M.AgentRun.agent.like("A5%"))
        run = workflow.latest_run(db, pid, "A5", "item:CH-03")
    r = c.post("/api/v1/corrections", json={"run_id": run.id, "object_table": "items", "object_id": it.id,
                                            "field": "quoted_lead_time_weeks", "new_value": 40, "comment": "Vendor revised the quote"})
    assert r.status_code == 201, r.text
    with Session() as db:
        corr = db.get(M.Correction, r.json()["id"])
        assert corr.new_value == 40 and corr.old_value == it.quoted_lead_time_weeks and corr.user_id
        assert _item(db, pid, "CH-03").quoted_lead_time_weeks == 40                                            # applied as input
        assert _count(db, M.AgentRun, M.AgentRun.project_id == pid, M.AgentRun.subject_key == "item:CH-03",
                      M.AgentRun.agent.like("A5%")) == a5 + 1                                                 # re-run
        ev = db.scalar(select(M.OutboxEvent).where(M.OutboxEvent.event == "USER_CORRECTION", M.OutboxEvent.project_id == pid))
        assert ev.status == "done" and ev.payload["correction_id"] == corr.id
        stamp = db.scalar(select(M.PassportEvent).where(M.PassportEvent.item_id == it.id, M.PassportEvent.event_type == "user_correction"))
        assert stamp is not None and "stale" in stamp.summary
        assert run.id in workflow.stale_runs(db, pid)
    listed = c.get("/api/v1/corrections", params={"project_id": pid}).json()
    assert any(x["id"] == r.json()["id"] for x in listed)


def test_corrections_are_scoped_to_the_owner(demo):
    with Session() as db:
        it = _item(db, demo["id"], "SWG-01")
    with TestClient(app) as other:
        other.post("/api/v1/identify", json={"name": "Someone Else", "email": "else@example.com"})
        r = other.post("/api/v1/corrections", json={"object_table": "items", "object_id": it.id, "field": "name", "new_value": "x"})
        assert r.status_code == 404
        r = other.post("/api/v1/corrections", json={"object_table": "items", "object_id": it.id, "field": "bad field!", "new_value": "x"})
        assert r.status_code == 422


def test_daily_tick_runs_once_per_local_date(demo):
    at = datetime(2031, 3, 3, 0, 45, tzinfo=timezone.utc)                       # 06:15 in Asia/Kolkata
    with Session() as db:
        assert workflow.daily_tick(db, at) >= 1
        assert workflow.daily_tick(db, at + timedelta(hours=2)) == 0                                           # same local date
        mark = db.scalar(select(M.SettingRow).where(M.SettingRow.key == "conductor.daily_tick"))
        assert mark.value == "2031-03-03"


def test_monday_digest(demo):
    out = Path(os.environ["OUTBOX_DIR"])
    monday = date(2031, 3, 3)
    assert monday.weekday() == 0
    at = datetime(monday.year, monday.month, monday.day, 2, 40, tzinfo=timezone.utc)     # 08:10 IST
    with Session() as db:
        assert workflow.maybe_send_digests(db, at - timedelta(days=1)) == 0                                   # Sunday: nothing
        before = set(out.glob("*.json")) if out.exists() else set()
        assert workflow.maybe_send_digests(db, at) >= 1
        assert workflow.maybe_send_digests(db, at + timedelta(minutes=20)) == 0                               # once per week
        mark = db.scalar(select(M.SettingRow).where(M.SettingRow.scope_id == demo["id"], M.SettingRow.key == "digest.last_week"))
        assert mark.value == "2031-W10"
    mails = [json.loads(f.read_text()) for f in set(out.glob("*.json")) - before]
    ours = [m for m in mails if m.get("to") == "conductor@example.com" and "weekly summary" in m.get("subject", "").lower()]
    assert ours
    body = next(m["body"] for m in ours if demo["name"] in m["subject"])
    assert "What changed since last week" in body and "Needs you" in body and "Top risks" in body and "SWG-01" in body
