"""`make bench`: models, cost and response time per agent run on the sample package (mean and p95 over 5 runs)."""
from __future__ import annotations

import statistics
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.agents.a2_vendor_trust.agent import VendorTrustAgent  # noqa: E402
from app.agents.a3_bid_leveling.agent import BidLevelingAgent  # noqa: E402
from app.agents.a4_submittal.agent import SubmittalAgent  # noqa: E402
from app.agents.a5_lead_time.agent import LeadTimeAgent  # noqa: E402
from app.agents.a6_global_watch.agent import GlobalWatchAgent  # noqa: E402
from app.agents.a6_global_watch.providers import DemoFeedProvider  # noqa: E402
from app.agents.a7_delivery_risk.agent import DeliveryRiskAgent, RiskInputs  # noqa: E402
from app.agents.a8_alternatives.agent import AlternativesAgent  # noqa: E402
from app.parsing.pdf import parse_pdf  # noqa: E402
from app.rag.ask import ask  # noqa: E402
from app.rag.demo_index import build  # noqa: E402

S = ROOT / "sample_docs"
spec = lambda: parse_pdf(S / "spec_26_13_00_MV_switchgear.pdf")  # noqa: E731
idx, _ = build()
CASES = {
    "A2 Vendor Trust (1 vendor)": ("rules + vendor_risk_rank (GBM)", lambda: VendorTrustAgent().run("Vendor A Switchgear Pvt Ltd (synthetic)", [parse_pdf(S / "bid_vendor_A.pdf")], quoted_total=4.2e7, peer_totals=[4.2e7, 3.9e7, 4e7])),
    "A3 Bid Leveling (3 bids, incl. parsing)": ("rules", lambda: BidLevelingAgent().run([parse_pdf(S / f"bid_vendor_{x}.pdf") for x in "ABC"], spec=spec())),
    "A4 Submittal Check (incl. parsing)": ("rules engine (pint)", lambda: SubmittalAgent().run(spec(), parse_pdf(S / "submittal_vendor_C.pdf"))),
    "A5 Lead Time": ("lead_time (quantile GBM + CQR)", lambda: LeadTimeAgent().run("SWG-01", "MV switchgear", "15kV", 62, "India", date(2026, 8, 10))),
    "A6 Global Watch (demo feed)": ("rubric classifier", lambda: GlobalWatchAgent().run(DemoFeedProvider().fetch(["Hormuz", "Bab-el-Mandeb"], None), [])),
    "A7 Delivery Risk (10,000 sims + what-ifs)": ("Monte Carlo (NumPy)", lambda: DeliveryRiskAgent().run(RiskInputs("SWG-01", date(2027, 9, 15), 10, {"p10": 55, "p50": 66, "p90": 84}, "rejected"))),
    "A8 Alternatives (3 datasheets)": ("rules engine", lambda: AlternativesAgent().run("SWG-01", spec(), [(parse_pdf(p), {}) for p in sorted((S / "datasheets").glob("*.pdf"))])),
    "Ask why (one question)": ("BM25 + char TF-IDF, extractive", lambda: ask(idx, "Why not Vendor B?")),
}
lines = ["| Run | Models | LLM tokens | Cost (USD) | Mean ms | p95 ms |", "|---|---|---|---|---|---|"]
for name, (models, fn) in CASES.items():
    t = []
    for _ in range(5):
        t0 = time.perf_counter(); fn(); t.append((time.perf_counter() - t0) * 1000)
    t.sort()
    lines.append(f"| {name} | {models} | 0 | 0.00 | {statistics.mean(t):.0f} | {t[-1]:.0f} |")
txt = "\n".join(lines) + "\n\nNo LLM is configured, so token use and cost are zero. Measured on this machine's CPU."
(ROOT / "reports/bench.md").write_text("# Models, cost and response time per run\n\n" + txt + "\n")
print(txt)
