"""A7 Delivery Risk (spec section 9, A7): vectorised Monte Carlo.

All randomness is drawn once as uniforms ("common random numbers"), and every
component is a deterministic function of those uniforms. Sensitivity and
what-if reruns reuse the same uniforms, so comparisons are fair and the run is
reproducible from (seed, inputs) (AC-A7.1)."""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

import numpy as np

from app.agents.base import BaseAgent, Envelope, RunMeta, SourceBook, band
from app.config import get_settings, load_yaml
from app.trust.numbers import verify_numbers


def tri(u: np.ndarray, a: float, c: float, b: float) -> np.ndarray:
    """Inverse CDF of Triangular(min a, mode c, max b); exact constant when a == b."""
    if b <= a:
        return np.full_like(u, float(a))
    fc = (c - a) / (b - a)
    return np.where(u < fc, a + np.sqrt(u * (b - a) * (c - a)), b - np.sqrt((1 - u) * (b - a) * (b - c)))


def fab_from_quantiles(u: np.ndarray, p10: float, p50: float, p90: float) -> np.ndarray:
    """Monotone interpolation in log space through (0.1,P10),(0.5,P50),(0.9,P90); tails extrapolated with the
    end slopes; clipped to [0.5*P10, 2*P90]. Returns weeks."""
    if p10 == p50 == p90:
        return np.full_like(u, float(p50))
    l10, l50, l90 = np.log([p10, p50, p90])
    s_lo, s_hi = (l50 - l10) / 0.4, (l90 - l50) / 0.4
    out = np.where(u <= 0.5, l50 + (u - 0.5) * s_lo, l50 + (u - 0.5) * s_hi)
    return np.clip(np.exp(out), 0.5 * p10, 2 * p90)


@dataclass
class RiskInputs:
    item_code: str
    required_on_site: date | None
    total_float_days: int | None
    lead_weeks: dict                    # {"p10","p50","p90"} from A5
    submittal_state: str = "approved"   # approved | rejected | under_review | not_submitted
    release_date: date | None = None    # actual release date when approved
    ship_mode: str = "road"             # road | sea | air
    lane_code: str | None = None
    sea_base_days: float | None = None
    is_import: bool = False
    events: list[dict] = field(default_factory=list)   # [{"id","status","delay_low","delay_high","location"}]
    today: date | None = None
    fixed: dict = field(default_factory=dict)          # tests: fix components to constants (days)


class DeliveryRiskAgent(BaseAgent):
    code, name, version = "A7", "delivery_risk", "1.0.0"

    def _seed(self, inp: RiskInputs) -> int:
        blob = json.dumps(asdict(inp), default=str, sort_keys=True)
        return (get_settings().risk_random_seed + int(hashlib.sha256(blob.encode()).hexdigest()[:8], 16)) % (2**32)

    def _components(self, inp: RiskInputs, U: dict, cfg: dict, over: dict | None = None) -> dict[str, np.ndarray]:
        over = over or {}
        s = get_settings()
        n = len(U["fab"])
        fx = inp.fixed
        # 1. submittal / release
        if "submittal" in fx:
            rel = np.full(n, float(fx["submittal"]))
        elif inp.submittal_state == "approved":
            rel = np.zeros(n)
        else:
            rmode = over.get("review_mode", s.review_cycle_days_mode)
            review = lambda u: tri(u, s.review_cycle_days_min, min(max(rmode, s.review_cycle_days_min), s.review_cycle_days_max), s.review_cycle_days_max)  # noqa: E731
            vr = cfg["vendor_revision_days"]
            revise = lambda u: tri(u, vr["min"], vr["mode"], vr["max"])  # noqa: E731
            p_next = cfg["rejection_prob_not_submitted"] if inp.submittal_state == "not_submitted" else cfg["rejection_prob_next_cycle"]
            rel = np.zeros(n)
            approved = np.zeros(n, dtype=bool)
            for k in range(cfg["max_review_cycles"]):
                if k == 0 and inp.submittal_state == "rejected":       # current cycle already rejected (known from A4)
                    rel += revise(U["rev"][:, k]) + review(U["rev_r"][:, k])
                    continue
                if k == 0 and inp.submittal_state in ("under_review", "not_submitted"):
                    rel += review(U["rev_r"][:, k])
                rejected = (U["rej"][:, k] < p_next) & ~approved
                rel += np.where(rejected, revise(U["rev"][:, k]) + review(U["rev_r"][:, k] if k else U["rev_r"][:, k + 1]), 0.0)
                approved |= ~rejected
        # 2. fabrication
        lw = over.get("lead_weeks", inp.lead_weeks)
        fab = np.full(n, float(fx["fabrication"])) if "fabrication" in fx else fab_from_quantiles(U["fab"], lw["p10"], lw["p50"], lw["p90"]) * 7
        if over.get("expedite_pct"):
            fab = fab * (1 - over["expedite_pct"] / 100)
        # 3. transport
        mode = over.get("ship_mode", inp.ship_mode)
        if "transport" in fx:
            ship = np.full(n, float(fx["transport"]))
        elif mode == "air":
            a = cfg["air_days"]; ship = tri(U["ship"], a["min"], a["mode"], a["max"])
        elif mode == "sea":
            base = over.get("sea_base_days", inp.sea_base_days or load_yaml("lanes.yaml")["default_sea_transit_days"])
            ship = base * np.exp(cfg["sea_lognormal_sigma"] * U["ship_z"])
        else:
            r = cfg["road_days"]; ship = tri(U["ship"], r["min"], r["mode"], r["max"])
        # 4. customs
        if "customs" in fx:
            cus = np.full(n, float(fx["customs"]))
        elif inp.is_import:
            c = cfg["customs_days"]; cus = tri(U["cus"], c["min"], c["mode"], c["max"])
        else:
            cus = np.zeros(n)
        # 5. disruptions
        dis = np.zeros(n)
        if "disruption" in fx:
            dis += float(fx["disruption"])
        else:
            avoid = set(over.get("avoid_locations", []))
            for j, e in enumerate(inp.events[: U["ev"].shape[1]]):
                if e.get("location") in avoid or mode == "air":
                    continue
                p = cfg["event_probability"].get(e["status"], 0.0)
                hit = U["ev"][:, j] < p
                dis += np.where(hit, e["delay_low"] + U["ev_d"][:, j] * (e["delay_high"] - e["delay_low"]), 0.0)
        # 6. last mile
        if "last_mile" in fx:
            site = np.full(n, float(fx["last_mile"]))
        else:
            lm = cfg["last_mile_days"]; site = tri(U["site"], lm["min"], lm["mode"], lm["max"])
        return {"submittal": rel, "fabrication": fab, "transport": ship, "customs": cus, "disruption": dis, "last_mile": site}

    def _uniforms(self, n: int, seed: int, n_events: int) -> dict:
        rng = np.random.default_rng(seed)
        return {"rej": rng.random((n, 4)), "rev": rng.random((n, 4)), "rev_r": rng.random((n, 5)), "fab": rng.random(n),
                "ship": rng.random(n), "ship_z": rng.standard_normal(n), "cus": rng.random(n),
                "ev": rng.random((n, max(n_events, 1))), "ev_d": rng.random((n, max(n_events, 1))), "site": rng.random(n)}

    def simulate(self, inp: RiskInputs, n: int | None = None, seed: int | None = None, over: dict | None = None,
                 U: dict | None = None) -> dict:
        cfg = load_yaml("risk.yaml")
        n = n or cfg["simulations"]
        seed = self._seed(inp) if seed is None else seed
        U = U or self._uniforms(n, seed, len(inp.events))
        comps = self._components(inp, U, cfg, over)
        total = sum(comps.values())
        today = inp.today or date.today()
        start = inp.release_date if (inp.submittal_state == "approved" and inp.release_date) else today
        return {"total_days": total, "components": comps, "start": start, "U": U, "seed": seed, "n": n}

    @staticmethod
    def _p_late(sim: dict, ros: date) -> float:
        slack = (ros - sim["start"]).days
        return float(np.mean(sim["total_days"] > slack))

    def run(self, inp: RiskInputs, what_if: dict | None = None, n: int | None = None) -> Envelope:
        t0 = time.perf_counter()
        cfg = load_yaml("risk.yaml")
        book = SourceBook()
        warnings: list[str] = []
        if inp.required_on_site is None:                                   # BR-51 / AC-02.1
            return Envelope(agent=self.agent_id, agent_version=self.version, run_id=self.new_run_id(),
                            subject={"type": "item", "id": inp.item_code, "code": inp.item_code}, status="insufficient_data",
                            summary=f"{inp.item_code}: required-on-site date needed before risk can be computed.",
                            result={"item_code": inp.item_code}, confidence=0.0, confidence_band="low",
                            handoff_reason="Add the required-on-site date for this item.")
        sim = self.simulate(inp, n=n, over=what_if)
        ros = inp.required_on_site
        slack = (ros - sim["start"]).days
        tot = sim["total_days"]
        late_days = np.maximum(0, tot - slack)
        p_late = float(np.mean(tot > slack))
        arr = {k: (sim["start"] + timedelta(days=int(round(float(np.percentile(tot, q)))))).isoformat()
               for k, q in (("p10", 10), ("p50", 50), ("p90", 90))}

        # sensitivity: fix each component at its median, same uniforms
        drivers = []
        for c, arr_c in sim["components"].items():
            if np.ptp(arr_c) == 0:
                continue
            fixed_tot = tot - arr_c + float(np.median(arr_c))
            delta = p_late - float(np.mean(fixed_tot > slack))
            delta_delay = float(np.mean(late_days)) - float(np.mean(np.maximum(0, fixed_tot - slack)))
            drivers.append({"component": c, "delta_p_late": round(delta, 3), "delta_expected_delay_days": round(delta_delay, 1),
                            "median_days": round(float(np.median(arr_c)), 1)})
        text = {"submittal": "Submittal not yet approved: review and resubmittal cycles",
                "fabrication": "Fabrication lead time range (A5)", "transport": "Transport time variability",
                "customs": "Customs clearance time", "disruption": "Active route disruptions (Global Watch)",
                "last_mile": "Last-mile delivery to site"}
        for d in drivers:
            d["text"] = f"{text[d['component']]} (median {d['median_days']:g} days)"
        # when p_late is saturated (0 or 1) the late-chance deltas are all zero; rank by delay contribution instead
        drivers.sort(key=lambda d: (-abs(d["delta_p_late"]), -abs(d["delta_expected_delay_days"]), -d["median_days"]))
        drivers = drivers[:3]

        actions = []
        if not what_if:
            base_p50 = float(np.median(tot))
            opts = []
            if inp.submittal_state != "approved":
                opts.append(("fast_track_review", "Fast-track review (mode 14 to 7 days)", {"review_mode": 7}))
            opts.append(("expedite_fabrication", f"Expedite fabrication ({cfg['expedite_default_pct']}% faster)", {"expedite_pct": cfg["expedite_default_pct"]}))
            if inp.ship_mode == "sea":
                opts.append(("air_freight", "Air freight instead of sea", {"ship_mode": "air"}))
                lane = next((l for l in load_yaml("lanes.yaml")["lanes"] if l["code"] == inp.lane_code), None)
                if lane and lane.get("alternative"):
                    avoided = [x for x in lane["legs"] if x not in lane["alternative"]["legs"]]
                    opts.append(("reroute", f"Reroute via {lane['alternative']['code']}",
                                 {"sea_base_days": lane["alternative"]["base_transit_days"], "avoid_locations": avoided}))
            for code, label, ov in opts:
                s2 = self.simulate(inp, n=sim["n"], over=ov, U=sim["U"])
                actions.append({"action": code, "label": label, "p_late_after": round(self._p_late(s2, ros), 3),
                                "days_saved_p50": round(base_p50 - float(np.median(s2["total_days"])))})
            actions.sort(key=lambda a: a["p_late_after"])

        crit = 1.0 if (inp.total_float_days is not None and inp.total_float_days <= cfg["critical_float_days"]) else 0.6
        sid = book.add({"type": "computation", "description": f"Monte Carlo, {sim['n']} simulations, seed {sim['seed']}"})
        for d in drivers:
            d["source_ids"] = [sid]
        exp_delay = float(np.mean(late_days))
        p90_delay = float(np.percentile(late_days, 90))
        narrative = (f"{inp.item_code} has a {p_late * 100:.0f}% chance of arriving after {ros.isoformat()}. "
                     f"The most likely arrival is {arr['p50']}, with an expected delay of {exp_delay:.0f} days.")
        if actions:
            best = min(actions, key=lambda a: (a["p_late_after"], -a["days_saved_p50"]))
            if best["p_late_after"] < p_late:
                narrative += f" Best single action: {best['label'].split(' (')[0].lower()}, which lowers the chance to {best['p_late_after'] * 100:.0f}%."
            elif best["days_saved_p50"] > 0:
                best = max(actions, key=lambda a: a["days_saved_p50"])
                narrative += (f" No single action brings it on time; {best['label'].split(' (')[0].lower()} saves about "
                              f"{best['days_saved_p50']} days. Discuss the required-on-site date or an alternative.")
        allowed = [p_late * 100, exp_delay] + [a["p_late_after"] * 100 for a in actions] + [a["days_saved_p50"] for a in actions] \
            + [cfg["expedite_default_pct"], 14, 7]
        stripped = narrative.replace(inp.item_code, "")
        for v in [ros.isoformat(), arr["p50"]] + [a["label"] for a in actions]:
            stripped = stripped.replace(v, "")
        bad = verify_numbers(stripped, allowed)
        if bad:
            warnings.append(f"Narrative removed: unsupported numbers {bad}")
            narrative = ""
        run_id = self.new_run_id()
        llm_res = None
        if narrative:                                                  # `a7.narrative`; the computed text is the fallback
            facts = [narrative] + [d["text"] for d in drivers] \
                + [f"{a['label']}: chance of late arrival after it {a['p_late_after'] * 100:.0f}%, saves {a['days_saved_p50']} days"
                   for a in actions]
            narrative, llm_res, w = llm_narrative(facts, narrative, run_id)
            warnings += [w] if w else []
        result = {"item_code": inp.item_code, "required_on_site": ros.isoformat(), "n_sims": sim["n"], "seed": sim["seed"],
                  "start_date": sim["start"].isoformat(), "p_late": round(p_late, 3), "expected_delay_days": round(exp_delay, 1),
                  "p90_delay_days": round(p90_delay, 1), "arrival": arr, "drivers": drivers, "actions": actions,
                  "criticality": crit, "rank_score": round(p_late * crit, 3), "what_if": what_if or {}, "narrative": narrative}
        lat = int((time.perf_counter() - t0) * 1000)
        low_inputs = inp.lead_weeks.get("method") == "quote_only"
        meta = RunMeta(latency_ms=lat)
        conf = 0.6 if low_inputs else 0.8
        if llm_res is not None:
            from app.llm.router import merge_meta
            meta = RunMeta(**{**merge_meta([llm_res], meta.model_dump()), "latency_ms": lat})
        return Envelope(agent=self.agent_id, agent_version=self.version, run_id=run_id,
                        subject={"type": "item", "id": inp.item_code, "code": inp.item_code}, status="ok",
                        summary=f"{inp.item_code}: {p_late * 100:.0f}% chance of missing {ros.isoformat()}"
                                + (" (rough estimate)" if low_inputs else "") + ".",
                        result=result, confidence=conf, confidence_band=band(conf),
                        sources=book.items, warnings=warnings, run_meta=meta)


def llm_narrative(facts: list[str], fallback: str, run_id: str | None = None):
    """`a7.narrative`: rewrite the computed facts in plain English. Every number must already be in the facts
    (numeric verifier, 12.3) and no model number / amount / URL may be new (12.2); otherwise the computed text is
    kept. Returns (text, llm_result | None, warning | None)."""
    from app.llm import router
    from app.trust.fabrication import unsupported_tokens
    from app.trust.grounding import new_figures
    from app.trust.numbers import numbers_in
    if not router.prompt_available("a7.narrative"):
        return fallback, None, None
    res = router.try_complete("a7.narrative", {"facts": facts}, run_id=run_id)
    if res is None:
        return fallback, None, None
    text, corpus = res.data.text.strip(), "\n".join(facts)
    bad = verify_numbers(text, numbers_in(corpus)) + unsupported_tokens(text, corpus) + new_figures(text, corpus)
    if bad or not text:
        return fallback, res, f"Model narrative rejected (unsupported: {bad}); computed summary shown."
    return text, res, None
