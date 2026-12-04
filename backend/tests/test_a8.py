"""A8: only datasheet products, rules-engine verdicts, TT-14 empty library abstains (AC-A8.1)."""
from app.agents.a8_alternatives.agent import AlternativesAgent
from app.config import REPO_ROOT
from app.parsing.pdf import parse_pdf

D = REPO_ROOT / "sample_docs"
SPEC = parse_pdf(D / "spec_26_13_00_MV_switchgear.pdf")
LIB = [(parse_pdf(p), {}) for p in sorted((D / "datasheets").glob("*.pdf"))]


def test_empty_library_abstains():
    e = AlternativesAgent().run("SWG-01", SPEC, [])
    assert e.status == "insufficient_data" and e.result["alternatives"] == [] and e.result["request_draft"]
    assert "No verified alternatives" in e.summary


def test_ranking_and_gaps():
    r = AlternativesAgent().run("SWG-01", SPEC, LIB).result
    names = [a["product"] for a in r["alternatives"]]
    assert names[0] == "MetalClad MX-17 (synthetic)" and r["alternatives"][0]["requirements_met"] == 6
    assert "PadMount PT-2500 (synthetic)" not in names                      # category filter
    kx = next(a for a in r["alternatives"] if a["product"].startswith("Compact KX-12"))
    assert not kx["all_mandatory_met"] and any("Rated voltage" in g for g in kx["gaps"])
    av = next(a for a in r["alternatives"] if a["product"].startswith("ArcVault"))
    assert av["needs_review"] == ["Type-test certificate"]                   # IEEE vs IEC: engineer judgement
    assert r["category_lead_time"]["label"].startswith("category estimate")


def test_no_invented_products():
    e = AlternativesAgent().run("SWG-01", SPEC, LIB)
    allowed = {"MetalClad MX-17 (synthetic)", "Compact KX-12 (synthetic)", "ArcVault AV-15 (synthetic)"}
    assert {a["product"] for a in e.result["alternatives"]} <= allowed
    assert all(s["verified"] for s in e.sources if s["type"] == "document" and "page" in s)
