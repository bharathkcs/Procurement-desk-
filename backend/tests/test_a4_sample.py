"""AC-A4.2: sample submittal verdicts equal answer_key.json."""
import json

from app.agents.a4_submittal.agent import SubmittalAgent
from app.config import REPO_ROOT
from app.parsing.pdf import parse_pdf

DOCS = REPO_ROOT / "sample_docs"
KEY = json.loads((DOCS / "answer_key.json").read_text())["submittal_check"]


def _run():
    return SubmittalAgent().run(parse_pdf(DOCS / "spec_26_13_00_MV_switchgear.pdf"),
                                parse_pdf(DOCS / "submittal_vendor_C.pdf"), item_code="SWG-01")


def test_verdicts_match_answer_key():
    env = _run()
    got = {c["req_code"]: c["verdict"] for c in env.result["checks"]}
    want = {c["req"].split()[0]: c["verdict"] for c in KEY["checks"]}
    assert got == want


def test_summary_and_lists():
    r = _run().result
    assert r["overall"] == KEY["summary"]["overall"] == "REVISE_AND_RESUBMIT"
    assert (r["counts"]["COMPLIES"], r["counts"]["DEVIATES"], r["counts"]["MISSING"]) == (6, 2, 1)
    assert r["not_in_spec"] == KEY["not_in_spec"]
    assert r["not_in_submittal"] == KEY["not_in_submittal"]
    assert r["est_resubmittal_days_p50"] > 0


def test_every_check_is_cited_and_verified():
    env = _run()
    assert env.status == "ok" and env.sources
    byid = {s["id"]: s for s in env.sources}
    assert all(s["verified"] for s in env.sources)
    for c in env.result["checks"]:
        assert c["spec_source_id"] in byid
        if c["verdict"] != "MISSING" or c["submittal"]:
            assert c["submittal_source_id"] in byid


def test_deterministic():
    a, b = _run().result, _run().result
    assert a == b
