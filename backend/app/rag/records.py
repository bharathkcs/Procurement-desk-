"""Decision records as text (spec 10.2 step 3): every agent output rendered into short
factual sentences so Ask why can cite "the decision record"."""
from __future__ import annotations

from app.rag.chunking import Chunk
from app.trust.numbers import fmt_inr


def _inr(x):
    return f"INR {x:,.0f}" if x is not None else "not stated"


def _indian(x: float) -> str:
    s = f"{int(round(x))}"
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts + [tail]) if parts else tail


def render(env: dict) -> list[Chunk]:
    a, r, rid = env["agent"], env["result"], env["run_id"]
    if env.get("status") == "insufficient_data" and not a.startswith("A8"):
        return [Chunk(f"rec:{rid}:0", "record", f"{env['summary']} {env.get('handoff_reason') or ''}".strip(), {"agent": a, "run_id": rid, "sentence": 0})]
    out: list[str] = []
    meta = {"agent": a, "run_id": rid}
    if a.startswith("A3"):
        for v in r.get("vendors", []):
            if v.get("quoted_total") is None:
                continue
            adders = "; ".join(f"{x['scope']} excluded, added INR {_indian(x['amount'])} ({x['basis'].replace('_', ' ')})"
                               for x in v["adders"] if x.get("amount")) or "no excluded items"
            excl = [x["scope"] for x in v.get("scope_treatment", []) if x["treatment"] in ("excluded", "priced_separately")]
            out.append(f"{v['vendor']} quoted price INR {_indian(v['quoted_total'])}. Adders: {adders}. "
                       f"Leveled total price including freight, testing and all excluded items: INR {_indian(v['leveled_total'])} ({fmt_inr(v['leveled_total'])}).")
            if excl:
                out.append(f"{v['vendor']} excluded: {', '.join(excl)}.")
            for c in v.get("conditions", []):
                out.append(f"{v['vendor']} {c['category'].replace('_', ' ')}: {c['text']}.")
            if v.get("delivery_weeks"):
                out.append(f"{v['vendor']} delivery {v['delivery_weeks']} weeks from approved drawings.")
        rec = r.get("recommended")
        if rec:
            out.append(f"Recommended vendor: {rec['vendor']} at {fmt_inr(rec['leveled_total'])}. Reason: {rec['reason']}.")
        for s in r.get("suspicious_content", []):
            out.append(f"Suspicious content in {s['document']} page {s['page']} was flagged and ignored.")
    elif a.startswith("A4"):
        who = f"{r['vendor']} " if r.get("vendor") else ""
        for c in r.get("checks", []):
            out.append(f"{who}submittal check {c['req_code']} {c['parameter']}: {c['verdict']}. Spec requires {c['spec']}; "
                       f"submittal states {c['submittal'] or 'nothing'}; rule {c['rule']}.")
        out.append(f"{who}submittal overall verdict: {r.get('overall')}.")
        for p in r.get("not_in_spec", []):
            out.append(f"The spec has no requirement for {p}; it is not stated in the spec.")
        for p in r.get("not_in_submittal", []):
            out.append(f"The submittal does not state the {p}; it is not stated in the submittal.")
    elif a.startswith("A2"):
        out.append(f"Vendor trust label for {r['vendor']}: {r['label']} ({r['checks_completed_pct']}% of checks completed).")
        for c in r.get("checks", []):
            src = f"source {c['source_name']}, checked {c['checked_at']}" if c.get("source_name") else "no source"
            out.append(f"{r['vendor']} {c['type'].replace('_', ' ')} check: {c['result'].replace('_', ' ')} ({c['evidence'] or 'no evidence'}; {src}).")
        for x in r.get("reasons", []):
            out.append(f"{r['vendor']} reason: {x['text']}.")
    elif a.startswith("A5"):
        w, d = r["weeks"], r["dates"]
        out.append(f"Delivery range for {r['item_code']} (method {r['method']}): P10 {w['p10']:g} weeks ({d['p10']}), P50 {w['p50']:g} weeks ({d['p50']}), "
                   f"P90 {w['p90']:g} weeks ({d['p90']}) after release on {r['release_date']}. There is no exact delivery date; this is a range, not a promise.")
        for x in r.get("drivers", []):
            out.append(f"Lead-time driver for {r['item_code']}: {x['text']}.")
    elif a.startswith("A7"):
        out.append(f"Delivery risk for {r['item_code']}: {r['p_late'] * 100:.0f}% chance of missing required-on-site date {r['required_on_site']}; "
                   f"arrival P10 {r['arrival']['p10']}, P50 {r['arrival']['p50']}, P90 {r['arrival']['p90']}.")
        for x in r.get("drivers", []):
            out.append(f"Delivery risk driver for {r['item_code']}: {x['text']}.")
    elif a.startswith("A6"):
        for e in r.get("events", []):
            out.append(f"Watch event at {e['location']}: {e['category'].replace('_', ' ')}, severity {e['severity_final']}, status {e['status']}, "
                       f"{e['sources_count']} source(s), first seen {e['first_seen']}. {e['message']}")
    elif a.startswith("A8"):
        alts = r.get("alternatives", [])
        if not alts:
            out.append(f"Alternatives for {r['item_code']}: no verified alternatives in the datasheet library.")
        for x in alts:
            out.append(f"Alternative product from datasheet {x['datasheet']}: {x['product']} by {x['manufacturer']}, meets "
                       f"{x['requirements_met']} of {x['requirements_total']} requirements.")
    return [Chunk(f"rec:{rid}:{i}", "record", s, {**meta, "sentence": i}) for i, s in enumerate(out)]
