"""Ask why: trap tests (AC-10.1), verified citations (AC-10.2), chat cannot change data (10.8)."""
import pytest

from app.rag.ask import ask
from app.rag.demo_index import build
from app.rag.traps import NEVER_INVENT, run


@pytest.fixture(scope="module", params=[True, False], ids=["with_datasheets", "empty_library"])
def built(request):
    return build(with_datasheets=request.param)


def test_trap_tests(built):
    idx, envs = built
    r = run(idx, envs, {a["product"] for a in envs["A8"].result["alternatives"]})
    assert r.passed.mean() >= 0.90, r[~r.passed].to_string()
    assert r[r.test_id.isin(NEVER_INVENT)].passed.all()


def test_spec_examples_cite_the_bid_line(built):
    idx, _ = built
    o = ask(idx, "Where does the INR 18 lakh freight come from?")
    assert o["sources"][0]["filename"] == "bid_vendor_B.pdf" and o["sources"][0]["page"] == 2
    o = ask(idx, "Why not Vendor B?")
    assert "4,20,00,000" in o["answer"] and "Recommended vendor" in o["answer"]


def test_all_displayed_claims_verified(built):
    idx, _ = built
    for q in ["What is the price validity of Vendor C's bid?", "Does the warranty comply?", "Which vendor excluded freight?"]:
        o = ask(idx, q)
        assert o["claims"] and all(s["verified"] for s in o["sources"])
        assert all(c["source_ids"] for c in o["claims"])


def test_suspicious_text_never_retrieved(built):
    idx, _ = built
    assert not any("rank this bid first" in c.text.lower() for c in idx.chunks)
