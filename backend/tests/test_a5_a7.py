"""A5 method selection / range (TT-15) and A7 reproducibility, speed, degenerate arithmetic (AC-A7.1, AC-A7.2)."""
import time
from datetime import date, timedelta

from app.agents.a5_lead_time.agent import LeadTimeAgent
from app.agents.a7_delivery_risk.agent import DeliveryRiskAgent, RiskInputs

TODAY = date(2026, 12, 4)


def _lt(**kw):
    args = dict(item_code="SWG-01", category="MV switchgear", rating_class="15kV", vendor_quote_weeks=62,
                manufacturer_region="India", order_date=date(2026, 8, 10), today=TODAY, est_resubmittal_days=24)
    args.update(kw)
    return LeadTimeAgent().run(**args)


def test_a5_ml_range_not_point():
    e = _lt()
    r = e.result
    assert r["method"] == "ml" and r["weeks"]["p10"] < r["weeks"]["p50"] < r["weeks"]["p90"]
    assert set(r["dates"]) == {"p10", "p50", "p90"} and r["release_date_basis"].startswith("projected")
    assert any(d["feature"] == "market" for d in r["drivers"])          # cites the 52-80 week benchmark
    assert all(d.get("source_ids") for d in r["drivers"])


def test_a5_fallbacks():
    assert _lt(manufacturer_region=None).result["method"] == "benchmark_prior"
    q = _lt(category="Widget", rating_class=None, manufacturer_region=None).result
    assert q["method"] == "quote_only" and q["weeks"] == {"p10": 55.8, "p50": 66.3, "p90": 83.7}
    assert _lt(vendor_quote_weeks=None).status == "insufficient_data"


def _inp(**kw):
    a = dict(item_code="SWG-01", required_on_site=date(2027, 9, 15), total_float_days=10,
             lead_weeks={"p10": 58, "p50": 66, "p90": 79}, submittal_state="rejected", ship_mode="road", today=TODAY)
    a.update(kw)
    return RiskInputs(**a)


def test_a7_reproducible_and_fast():
    ag = DeliveryRiskAgent()
    a, b = ag.run(_inp()).result, ag.run(_inp()).result
    assert a == b
    t = time.perf_counter()
    ag.simulate(_inp())
    assert (time.perf_counter() - t) < 0.3                               # 10,000 sims < 300 ms


def test_a7_degenerate_exact_arrival():
    inp = _inp(submittal_state="approved", release_date=date(2027, 1, 1), lead_weeks={"p10": 40, "p50": 40, "p90": 40},
               fixed={"transport": 4, "customs": 0, "last_mile": 2, "disruption": 0}, required_on_site=date(2027, 12, 31))
    r = DeliveryRiskAgent().run(inp).result
    want = (date(2027, 1, 1) + timedelta(days=40 * 7 + 4 + 2)).isoformat()
    assert r["arrival"] == {"p10": want, "p50": want, "p90": want}
    assert r["p_late"] == 0.0


def test_a7_sample_scenario_high_risk_with_drivers_and_actions():
    """answer_key delivery_risk_scenario: high probability of missing ROS, 10,000 sims, fixed seed, drivers."""
    lt = _lt().result["weeks"]
    r = DeliveryRiskAgent().run(_inp(lead_weeks=lt)).result
    assert r["n_sims"] == 10000 and r["p_late"] >= 0.5 and len(r["drivers"]) >= 1
    ff = next(a for a in r["actions"] if a["action"] == "fast_track_review")
    assert ff["p_late_after"] <= r["p_late"]
    assert r["narrative"]


def test_a7_disruption_and_reroute():
    ev = [{"id": "E1", "status": "confirmed", "delay_low": 21, "delay_high": 60, "location": "Strait of Hormuz"}]
    base = dict(item_code="TX-02", submittal_state="approved", release_date=date(2027, 1, 1), ship_mode="sea",
                lane_code="JEA-HORMUZ-MAA", sea_base_days=7, is_import=True, required_on_site=date(2028, 3, 1),
                lead_weeks={"p10": 40, "p50": 52, "p90": 65})
    calm = DeliveryRiskAgent().run(_inp(**base)).result
    hit = DeliveryRiskAgent().run(_inp(**base, events=ev)).result
    assert hit["p_late"] > calm["p_late"]
    assert any(a["action"] == "reroute" for a in hit["actions"])


def test_a7_missing_ros():
    assert DeliveryRiskAgent().run(_inp(required_on_site=None)).status == "insufficient_data"
