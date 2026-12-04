"""Builds the sample project's Ask-why index by running every agent over sample_docs/.
Used by the trap-test runner and tests; the API builds the same index from the database."""
from __future__ import annotations

import json
from datetime import date

from app.agents.a2_vendor_trust.agent import VendorTrustAgent
from app.agents.a3_bid_leveling.agent import BidLevelingAgent
from app.agents.a4_submittal.agent import SubmittalAgent
from app.agents.a5_lead_time.agent import LeadTimeAgent
from app.agents.a6_global_watch.agent import GlobalWatchAgent
from app.agents.a6_global_watch.providers import DemoFeedProvider
from app.agents.a7_delivery_risk.agent import DeliveryRiskAgent, RiskInputs
from app.agents.a8_alternatives.agent import AlternativesAgent
from app.config import REPO_ROOT
from app.parsing.pdf import parse_pdf
from app.rag.ask import Index
from app.rag.chunking import chunk_document
from app.rag.records import render

D = REPO_ROOT / "sample_docs"


def build(with_datasheets: bool = True, with_watch: bool = True, today: date = date(2026, 12, 4)) -> tuple[Index, dict]:
    spec = parse_pdf(D / "spec_26_13_00_MV_switchgear.pdf")
    bids = {x: parse_pdf(D / f"bid_vendor_{x}.pdf") for x in "ABC"}
    sub = parse_pdf(D / "submittal_vendor_C.pdf")
    envs = {}
    a3 = BidLevelingAgent().run(list(bids.values()), spec=spec, package_code="SWG-01")
    totals = {v["vendor"]: v["quoted_total"] for v in a3.result["vendors"]}
    peers = list(totals.values())
    labels = {}
    for x, d in bids.items():
        name = next(v for v in totals if v.startswith(f"Vendor {x}"))
        e = VendorTrustAgent().run(name, [d], quoted_total=totals[name], peer_totals=peers)
        envs[f"A2:{x}"] = e
        labels[name] = e.result["label"]
    envs["A3"] = a3 = BidLevelingAgent().run(list(bids.values()), spec=spec, package_code="SWG-01", trust_labels=labels)
    envs["A4"] = a4 = SubmittalAgent().run(spec, sub, item_code="SWG-01")
    envs["A5"] = a5 = LeadTimeAgent().run("SWG-01", "MV switchgear", "15kV", 62, "India", date(2026, 8, 10), today=today,
                                          est_resubmittal_days=a4.result["est_resubmittal_days_p50"])
    envs["A7"] = DeliveryRiskAgent().run(RiskInputs("SWG-01", date(2027, 9, 15), 10, a5.result["weeks"], "rejected", today=today))
    if with_watch:
        items = [{"code": "TX-02", "route": ["Jebel Ali", "Strait of Hormuz", "Chennai Port"]},
                 {"code": "CH-03", "route": ["Port of Hamburg", "Suez Canal", "Bab-el-Mandeb Strait", "Chennai Port"]}]
        envs["A6"] = GlobalWatchAgent().run(DemoFeedProvider().fetch(["Hormuz", "Bab-el-Mandeb", "Suez"], None), items)
    lib = [(parse_pdf(p), {}) for p in sorted((D / "datasheets").glob("*.pdf"))] if with_datasheets else []
    envs["A8"] = AlternativesAgent().run("SWG-01", spec, lib)
    chunks = []
    for name, doc, kind in [("spec", spec, "spec"), ("bid_A", bids["A"], "bid"), ("bid_B", bids["B"], "bid"), ("bid_C", bids["C"], "bid"),
                            ("sub_C", sub, "submittal")]:
        chunks += chunk_document(doc, name, {"kind": kind})
    for d, _ in lib:
        chunks += chunk_document(d, d.filename, {"kind": "datasheet"})
    for e in envs.values():
        chunks += render(json.loads(e.model_dump_json()))
    return Index(chunks), envs
