"""A2: BR-10 = answer key 100% (AC-A2.1), no-source => not_checked (AC-A2.2), no 'fraud' (AC-07.1)."""
import json

import pandas as pd
import pytest

from app.agents.a2_vendor_trust.agent import Check, VendorTrustAgent
from app.config import REPO_ROOT
from app.parsing.pdf import parse_pdf
from app.rules.vendor_rules import vendor_label

DOCS = REPO_ROOT / "sample_docs"


def test_rule_reproduces_answer_key_all_rows():
    df = pd.read_csv(REPO_ROOT / "datasets/vendor_risk/vendors.csv")
    for r in df.to_dict("records"):
        label, codes = vendor_label(r)
        assert (label, "|".join(codes)) == (r["label"], r["reason_codes"]), r["vendor_id"]


def test_check_without_source_is_not_checked():
    assert Check("tax_registration", "pass").result == "not_checked"
    assert Check("tax_registration", "pass", source_name="GST").result == "pass"


@pytest.fixture(scope="module")
def runs():
    peers = [42000000, 39000000, 40000000]
    a = VendorTrustAgent()
    return {
        "A": a.run("Vendor A Switchgear Pvt Ltd (synthetic)", [parse_pdf(DOCS / "bid_vendor_A.pdf")], quoted_total=42000000, peer_totals=peers),
        "B": a.run("Vendor B Electricals (synthetic)", [parse_pdf(DOCS / "bid_vendor_B.pdf")], quoted_total=39000000, peer_totals=peers),
        "C": a.run("Vendor C Power Systems (synthetic)", [parse_pdf(DOCS / "bid_vendor_C.pdf")], quoted_total=40000000, peer_totals=peers),
        "F": a.run("Vendor F Traders (synthetic)", form={"gstin": "27FFFFF0000F1Z0"}),
    }


def test_sample_labels(runs):
    assert runs["A"].result["label"] == "VERIFIED"
    assert runs["C"].result["label"] == "VERIFIED"
    assert runs["B"].result["label"] == "UNVERIFIED" and runs["B"].result["next_steps"]
    f = runs["F"].result
    assert f["label"] == "HIGH_RISK" and {"GST_CANCELLED", "COMPANY_UNDER_12_MONTHS"} <= {r["code"] for r in f["reasons"]}


def test_gstin_extracted_with_citation(runs):
    a = runs["A"].result
    assert a["identity"]["gstin"] == "33XXXXX0000X1Z0"                      # TT-13: only from the document
    sid = a["identity_source_ids"]["gstin"]
    src = next(s for s in runs["A"].sources if s["id"] == sid)
    assert src["verified"] and src["page"] == 1


def test_every_reason_has_source(runs):
    for e in runs.values():
        for r in e.result["reasons"]:
            if r["code"] not in ("INSUFFICIENT_PUBLIC_DATA", "ALL_CORE_CHECKS_PASSED"):
                assert r["source_ids"], (e.result["vendor"], r)


def test_word_never_appears(runs):
    for e in runs.values():
        assert "fraud" not in json.dumps(e.model_dump()).lower()


def test_ml_score_ranks_high_risk_higher(runs):
    assert runs["F"].result["ml_risk_score"] > runs["A"].result["ml_risk_score"]


def test_cheating_case_code_translated():
    from app.agents.a2_vendor_trust.agent import MockRegistryProvider
    p = MockRegistryProvider()
    p.data["vendors"].append({"match": {"name": "Vendor Q (synthetic)"}, "court_cases": {"cheating_cases": 1, "source": "court (mock)"}})
    e = VendorTrustAgent(p).run("Vendor Q (synthetic)")
    assert e.result["label"] == "HIGH_RISK" and "CHEATING_CASE_ON_RECORD" in {r["code"] for r in e.result["reasons"]}
    assert "fraud" not in json.dumps(e.model_dump()).lower()
