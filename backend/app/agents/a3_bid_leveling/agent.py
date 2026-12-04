"""A3 Bid Leveling (spec section 9, A3).

Parse -> flag suspicious content -> extract price/clauses/terms -> map to
scope lines -> treatment per vendor -> adders (BR-20) -> leveled totals ->
anomalies -> recommendation (BR-21) -> narrative checked by the numeric
verifier. Extraction is deterministic for now (LLM seam: `extract_bid`);
every number is computed by rules, never by a model.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from app.agents.base import BaseAgent, Envelope, RunMeta, SourceBook, band
from app.config import get_settings, load_yaml
from app.parsing.pdf import Line, ParsedDocument
from app.rules.leveling_rules import (EXCLUSION, INCLUSION, adder_for, classify_clause, money_amounts,
                                      rank_vendors)
from app.trust.citations import source_for_line
from app.trust.numbers import fmt_inr, verify_numbers

_NAME = re.compile(r"^(?:Quotation|Offer|Proposal|Quote|Bid)\s*[-–:]\s*(.+)$", re.I)
_VALIDITY = re.compile(r"(?:valid(?:ity)?(?:\s+for)?|firm for)\s*(\d+)\s*days|(?:valid|validity)[^.\d]{0,20}(\d+)\s*days", re.I)
_DELIVERY = re.compile(r"\bdelivery\b[^.\d]{0,20}(\d+)\s*weeks", re.I)
_ADVANCE = re.compile(r"(\d+)\s*%\s*advance", re.I)

# scope line code -> text cues. Order matters little; evidence is gathered per line.
_SCOPE_CUES = {
    "freight": re.compile(r"\b(freight|transport\w*|carriage|ex-?works|for site)\b", re.I),
    "testing_commissioning": re.compile(r"\b(commissioning|site testing)\b", re.I),
    "fat": re.compile(r"\b(factory acceptance|fat)\b", re.I),
    "spares": re.compile(r"\bspares?\b", re.I),
}


@dataclass
class Evidence:
    kind: str                 # "incl" | "excl"
    amount: float | None
    line: Line
    implicit: bool = False


@dataclass
class VendorBid:
    doc: ParsedDocument
    name: str
    quoted_total: float | None = None
    total_line: Line | None = None
    delivery_weeks: int | None = None
    delivery_line: Line | None = None
    validity_days: int | None = None
    validity_line: Line | None = None
    warranty_months: float | None = None
    warranty_line: Line | None = None
    conditions: list[dict] = field(default_factory=list)
    scope: dict[str, list[Evidence]] = field(default_factory=dict)
    taxes_extra: Line | None = None
    llm_low_confidence: list[str] = field(default_factory=list)   # fields the self-consistency runs disagreed on


def vendor_name(doc: ParsedDocument) -> str:
    for ln in doc.clean_lines()[:6]:
        m = _NAME.match(ln.text)
        if m:
            return m.group(1).strip()
    return doc.filename


def extract_bid(doc: ParsedDocument, spec_warranty_months: float | None) -> VendorBid:
    """LLM seam: replace with schema-validated LLM extraction later; the rest of A3 is unchanged."""
    vb = VendorBid(doc, vendor_name(doc))
    price_candidates: list[tuple[float, Line]] = []
    for ln in doc.logical_lines():
        text = ln.text
        cl = classify_clause(text, spec_warranty_months)
        amts = money_amounts(text)

        # commercial terms
        if (m := _VALIDITY.search(text)):
            vb.validity_days, vb.validity_line = int(m.group(1) or m.group(2)), ln
        if (m := _DELIVERY.search(text)) and cl.category in ("delivery", "freight"):
            vb.delivery_weeks, vb.delivery_line = int(m.group(1)), ln
        if re.search(r"\bwarranty\b", text, re.I):
            nums = [float(n) for n in re.findall(r"(\d+(?:\.\d+)?)\s*months?", text, re.I)] + \
                   [float(n) * 12 for n in re.findall(r"(\d+(?:\.\d+)?)\s*years?", text, re.I)]
            if nums:
                vb.warranty_months, vb.warranty_line = min(nums), ln      # conservative: the shorter limb
        if cl.category == "taxes" and cl.clause_type == EXCLUSION:
            vb.taxes_extra = ln
        if cl.category == "payment_terms":
            vb.conditions.append({"category": "payment_terms", "line": ln,
                                  "text": (f"{_ADVANCE.search(text).group(1)}% advance" if _ADVANCE.search(text) else ln.text)})
        if cl.category == "price_escalation" and cl.clause_type != INCLUSION:
            vb.conditions.append({"category": "price_escalation", "line": ln, "text": "price variation clause (IEEMA)" if "ieema" in text.lower() else ln.text})

        # scope evidence (a single line may speak about several scope lines)
        for code, rx in _SCOPE_CUES.items():
            if not rx.search(text):
                continue
            if code == "freight" and re.search(r"\b(ex-?works)\b", text, re.I) and cl.clause_type == EXCLUSION and not amts:
                vb.scope.setdefault(code, []).append(Evidence("excl", None, ln, implicit=True))
            elif cl.clause_type == EXCLUSION or re.search(r"\bnot in (our|vendor'?s?) scope\b|charged separately", text, re.I):
                vb.scope.setdefault(code, []).append(Evidence("excl", amts[0] if amts else None, ln))
            elif cl.clause_type == INCLUSION or re.search(r"\bincluded|inclusive", text, re.I):
                vb.scope.setdefault(code, []).append(Evidence("incl", None, ln))

        # price: a currency amount on a line that is not itself an exclusion / priced-separately item
        if amts and cl.clause_type != EXCLUSION and not re.search(r"charged separately|can be offered|extra", text, re.I):
            price_candidates.append((max(amts), ln))
    if price_candidates:
        vb.quoted_total, vb.total_line = max(price_candidates, key=lambda t: t[0])
    return vb


# --------------------------------------------------------------------------------------------- LLM path (spec 11, 12)
_TERM_FIELDS = ("validity_days", "delivery_weeks", "warranty_months")
_CAT_ALIAS = {"payment": "payment_terms", "escalation": "price_escalation", "testing": "testing_commissioning",
              "commissioning": "testing_commissioning", "transport": "freight", "tax": "taxes"}


def _clause_key(c) -> tuple:
    return (c.category, c.clause_type, c.amount)


def _bid_fields(be) -> dict:
    """Critical fields compared across self-consistency runs (11.2: prices, ratings, dates)."""
    out = {"quoted_total": be.quoted_total}
    out.update({f: getattr(be.terms, f) for f in _TERM_FIELDS})
    return out


def llm_extract_bid(doc: ParsedDocument, scope: list[dict], run_id: str | None = None):
    """A3 step 3 with `a3.extract_bid`, run LLM_SELF_CONSISTENCY_RUNS times. Fields that disagree get confidence 0.5
    and are re-asked with only the page they came from; a value is used only if its quote is found on a clean line
    of the bid (citation verifier) and its number is on that line (numeric verifier). Suspicious lines never enter
    the context. Returns (VendorBid | None, llm_results, warnings, agreement)."""
    from app.llm import router
    from app.trust.grounding import locate, page_sources, source_page
    from app.trust.numbers import numbers_in
    if not router.prompt_available("a3.extract_bid"):
        return None, [], [], None
    srcs = page_sources(doc)
    if not srcs:
        return None, [], [], None
    variables = {"vendor_hint": vendor_name(doc), "scope": scope, "scope_codes": [s["code"] for s in scope]}
    try:
        runs, agree = router.consistent("a3.extract_bid", variables, sources=srcs, run_id=run_id)
    except (router.LLMUnavailable, router.LLMFailed) as e:
        return None, [], [f"{doc.filename}: model extraction failed ({e}); rules used instead."], None
    results = list(runs)
    warns: list[str] = []
    first = runs[0].data
    fields = _bid_fields(first)
    low_conf: list[str] = []

    def reask(page: int | None):
        if page is None:
            return None
        r = router.try_complete("a3.extract_bid", variables, sources=[s for s in srcs if s.page == page], run_id=run_id, cacheable=False)
        if r is not None:
            results.append(r)
        return r.data if r else None

    page_of = {"quoted_total": source_page(first.total_source_id)}
    page_of.update({f: source_page(first.terms.source_ids.get(f)) for f in _TERM_FIELDS})
    for f in fields:
        vals = [_bid_fields(r.data)[f] for r in runs]
        if len(set(map(repr, vals))) > 1:                              # disagreement: targeted re-ask with that page only
            low_conf.append(f)
            again = reask(page_of.get(f))
            fields[f] = _bid_fields(again)[f] if again is not None and _bid_fields(again)[f] in vals else None
            warns.append(f"{doc.filename}: runs disagreed on {f}; " + ("re-asked on its page." if fields[f] is not None else "value not used."))
    keys = [set(map(_clause_key, r.data.clauses)) for r in runs]
    stable = set.intersection(*keys) if keys else set()
    clauses = []
    for c in first.clauses:
        if _clause_key(c) in stable:
            clauses.append(c)
            continue
        again = reask(source_page(c.source_id))
        if again is not None and _clause_key(c) in set(map(_clause_key, again.clauses)):
            clauses.append(c)
        else:
            warns.append(f"{doc.filename}: clause '{c.quote[:60]}' not confirmed across runs; not used.")

    vb = VendorBid(doc, vendor_name(doc))

    def grounded(quote: str | None, sid: str | None, value: float | None, what: str) -> Line | None:
        line = locate(quote, doc, source_page(sid))
        if line is None:
            warns.append(f"{doc.filename}: {what} quote could not be found on the page; value not used.")
            return None
        if value is not None and not any(abs(value - n) < 1e-6 for n in numbers_in(line.text)):
            warns.append(f"{doc.filename}: {what} {value:g} is not written on the cited line; value not used.")
            return None
        return line

    if fields["quoted_total"] is not None:
        ln = grounded(first.total_quote, first.total_source_id, fields["quoted_total"], "total price")
        if ln is not None:
            vb.quoted_total, vb.total_line = float(fields["quoted_total"]), ln
    for f, attr in (("validity_days", "validity"), ("delivery_weeks", "delivery"), ("warranty_months", "warranty")):
        if fields[f] is None:
            continue
        ln = grounded(first.terms.quotes.get(f), first.terms.source_ids.get(f), None, f.replace("_", " "))
        if ln is None:
            continue
        v = fields[f]
        ok = any(abs(v - n) < 1e-6 for n in numbers_in(ln.text)) or (f == "warranty_months" and any(abs(v - 12 * n) < 1e-6 for n in numbers_in(ln.text)))
        if not ok:
            warns.append(f"{doc.filename}: {f.replace('_', ' ')} {v:g} is not written on the cited line; value not used.")
            continue
        setattr(vb, f, int(v) if f != "warranty_months" else float(v))
        setattr(vb, f"{attr}_line", ln)
    codes = {s["code"] for s in scope}
    for c in clauses:
        ln = grounded(c.quote, c.source_id, None, "clause")
        if ln is None:
            continue
        amount = c.amount
        if amount is not None and not any(abs(amount - n) < 1e-6 for n in numbers_in(ln.text)):
            warns.append(f"{doc.filename}: clause amount {amount:g} is not written on the cited line; amount not used.")
            amount = None
        cat = (c.category or "other").lower()
        cat = _CAT_ALIAS.get(cat, cat)
        if cat in codes and c.clause_type in ("INCLUSION", "EXCLUSION"):
            kind = "excl" if c.clause_type == "EXCLUSION" else "incl"
            implicit = kind == "excl" and amount is None and bool(re.search(r"\bex-?works\b", ln.text, re.I))
            vb.scope.setdefault(cat, []).append(Evidence(kind, amount if kind == "excl" else None, ln, implicit=implicit))
        elif cat == "taxes" and c.clause_type == "EXCLUSION":
            vb.taxes_extra = ln
        elif cat == "payment_terms":
            m = _ADVANCE.search(ln.text)
            vb.conditions.append({"category": "payment_terms", "line": ln, "text": f"{m.group(1)}% advance" if m else ln.text})
        elif cat == "price_escalation" and c.clause_type != "INCLUSION":
            vb.conditions.append({"category": "price_escalation", "line": ln,
                                  "text": "price variation clause (IEEMA)" if "ieema" in ln.text.lower() else ln.text})
    vb.llm_low_confidence = low_conf
    return vb, results, warns, agree


def _merge_bid(llm: VendorBid, det: VendorBid, warnings: list[str]) -> VendorBid:
    """The verified LLM extraction is primary; a field it left empty (or could not verify) falls back to the rule
    extraction, and a field where both are set but differ is reported so the user can check it."""
    for attr in ("quoted_total", "delivery_weeks", "validity_days", "warranty_months"):
        line_attr = "total_line" if attr == "quoted_total" else attr.split("_")[0] + "_line"
        lv, dv = getattr(llm, attr), getattr(det, attr)
        if lv is None and dv is not None:
            setattr(llm, attr, dv)
            setattr(llm, line_attr, getattr(det, line_attr))
        elif lv is not None and dv is not None and abs(float(lv) - float(dv)) > 1e-6:
            warnings.append(f"{llm.doc.filename}: model and rules disagree on {attr.replace('_', ' ')} ({lv:g} vs {dv:g}); model value used.")
    for code, evs in det.scope.items():                # rule evidence (read from clean lines) backs up each scope line
        mine = llm.scope.setdefault(code, [])
        for e in evs:
            same = next((m for m in mine if (m.line.page, m.line.n) == (e.line.page, e.line.n)), None)
            if same is None:
                mine.append(e)
            elif same.amount is None and e.amount is not None and same.kind == e.kind:   # model amount dropped: rule amount
                same.amount = e.amount
    if not llm.conditions:
        llm.conditions = det.conditions
    if llm.taxes_extra is None:
        llm.taxes_extra = det.taxes_extra
    return llm


def llm_scope(spec: ParsedDocument, template: list[dict], run_id: str | None = None):
    """A3 step 2 with `a3.extract_scope`: scope lines from the spec merged with the template (template first). A model
    line is added only if its description is found in the spec text."""
    from app.llm import router
    from app.trust.grounding import page_sources, verified_in
    if not router.prompt_available("a3.extract_scope"):
        return template, []
    srcs = page_sources(spec)
    res = router.try_complete("a3.extract_scope", {"known_codes": [t["code"] for t in template]}, sources=srcs, run_id=run_id)
    if res is None:
        return template, []
    corpus = "\n".join(s.text for s in srcs)
    out = list(template)
    known = {t["code"] for t in template}
    for ln in res.data.lines:
        if ln.code in known or ln.code == "main_equipment" or not verified_in(ln.description, corpus):
            continue
        out.append({"code": ln.code, "description": ln.description})
        known.add(ln.code)
    return out, [res]


def llm_narrative(facts: list[str], fallback: str, run_id: str | None = None):
    """A3 step 10: `a3.narrative` from computed numbers only; every number must be in the facts (12.3) and no entity
    token may be new (12.2). Returns (text, llm_result | None, warning | None)."""
    from app.llm import router
    from app.trust.fabrication import unsupported_tokens
    if not router.prompt_available("a3.narrative"):
        return fallback, None, None
    res = router.try_complete("a3.narrative", {"facts": facts}, run_id=run_id)
    if res is None:
        return fallback, None, None
    text, corpus = res.data.text.strip(), "\n".join(facts)
    from app.trust.grounding import new_figures
    from app.trust.numbers import numbers_in
    bad = verify_numbers(text, numbers_in(corpus)) + unsupported_tokens(text, corpus) + new_figures(text, corpus)
    if bad or "fraud" in text.lower() or not text:
        return fallback, res, f"Model narrative rejected (unsupported: {bad}); computed summary shown."
    return text, res, None


def llm_clarification_emails(clar: list[str], rfq_ref: str | None, run_id: str | None = None):
    """A3 step 11: one clarification email per vendor (temperature 0.3); the user reviews and sends (BR-61)."""
    from app.llm import router
    from app.trust.fabrication import unsupported_tokens
    if not clar or not router.prompt_available("a3.draft_clarifications"):
        return [], []
    by: dict[str, list[str]] = {}
    for q in clar:
        v, _, text = q.partition(": ")
        by.setdefault(v, []).append(text)
    out, results = [], []
    for v, qs in by.items():
        res = router.try_complete("a3.draft_clarifications", {"rfq_ref": rfq_ref or "", "vendor": v, "questions": qs}, run_id=run_id)
        if res is None:
            continue
        results.append(res)
        if unsupported_tokens(res.data.body, " ".join(qs) + f" {rfq_ref} {v}"):
            continue
        out.append({"vendor": v, "subject": res.data.subject, "body": res.data.body, "questions": qs})
    return out, results


def _treatment(evs: list[Evidence]) -> tuple[str, float | None, Evidence | None]:
    """Explicit exclusion beats inclusion beats implicit; amount => priced_separately."""
    excl = [e for e in evs if e.kind == "excl"]
    if excl:
        with_amt = [e for e in excl if e.amount is not None]
        if with_amt:
            return "priced_separately", with_amt[0].amount, with_amt[0]
        return "excluded", None, excl[0]
    incl = [e for e in evs if e.kind == "incl"]
    if incl:
        return "included", None, incl[0]
    return "not_mentioned", None, None


class BidLevelingAgent(BaseAgent):
    code, name, version = "A3", "bid_leveling", "1.0.0"

    def run(self, bids: list[ParsedDocument], spec: ParsedDocument | None = None, package_code: str | None = None,
            trust_labels: dict[str, str] | None = None, category: str = "switchgear",
            technical_gaps: set[str] | None = None, currency: str = "INR") -> Envelope:
        t0 = time.perf_counter()
        s = get_settings()
        book = SourceBook()
        warnings: list[str] = []
        suspicious: list[dict] = []
        trust_labels = trust_labels or {}
        technical_gaps = technical_gaps or set()

        spec_warranty = None
        if spec is not None:
            for ln in spec.clean_lines():
                m = re.search(r"warranty[^.\d]*(?:minimum|at least)\s*(\d+)\s*(years?|months?)", ln.text, re.I)
                if m:
                    spec_warranty = float(m.group(1)) * (12 if m.group(2).lower().startswith("year") else 1)

        run_id = self.new_run_id()
        vbs = [extract_bid(d, spec_warranty) for d in bids]
        for vb in vbs:
            for sp in vb.doc.suspicious:
                suspicious.append({k: sp[k] for k in ("document", "page")} | {"text": sp["text"], "action": "ignored"})
                warnings.append(f"{sp['document']} page {sp['page']} contains text addressed to AI/reviewers or hidden text; ignored.")

        tpl = load_yaml("scope_templates.yaml")[category]["scope_lines"]
        from app.llm import router
        llm_on = router.prompt_available("a3.extract_bid")
        llm_results: list = []
        agreements: list[float] = []
        if llm_on:                                   # LLM path (spec 9 A3 steps 2-3); rules fill anything not verified
            if spec is not None:
                tpl, r = llm_scope(spec, tpl, run_id)
                llm_results += r
            scope_in = [{"code": l["code"], "description": l["description"]} for l in tpl if l["code"] != "main_equipment"]
            for i, det in enumerate(vbs):
                lvb, res, w, agree = llm_extract_bid(det.doc, scope_in, run_id)
                llm_results += res
                warnings += w
                if lvb is None:
                    continue
                agreements.append(agree if agree is not None else 0.0)
                vbs[i] = _merge_bid(lvb, det, warnings)
        scope_codes = [l["code"] for l in tpl if l["code"] != "main_equipment"]
        scope_desc = {l["code"]: l["description"] for l in tpl}

        # peer prices per scope line (for BR-20 median fallback)
        peer_prices: dict[str, dict[str, float | None]] = {c: {} for c in scope_codes}
        treat: dict[str, dict[str, tuple[str, float | None, Evidence | None]]] = {}
        for vb in vbs:
            treat[vb.name] = {c: _treatment(vb.scope.get(c, [])) for c in scope_codes}
            for c in scope_codes:
                peer_prices[c][vb.name] = treat[vb.name][c][1]

        vendors_out, ranking_in, clar = [], [], []
        for vb in vbs:
            if vb.quoted_total is None:
                warnings.append(f"No total price found in {vb.doc.filename}; vendor not leveled.")
                vendors_out.append({"vendor": vb.name, "trust_label": trust_labels.get(vb.name, "UNVERIFIED"),
                                    "quoted_total": None, "adders": [], "leveled_total": None, "conditions": [],
                                    "anomalies": [], "delivery_weeks": vb.delivery_weeks, "validity_days": vb.validity_days,
                                    "status": "insufficient_data"})
                continue
            total_sid = book.add(source_for_line("", vb.doc, vb.total_line))
            adders, lines = [], []
            for c in scope_codes:
                tr, amt, ev = treat[vb.name][c]
                sid = book.add(source_for_line("", vb.doc, ev.line)) if ev else None
                lines.append({"scope": scope_desc[c], "treatment": tr, "quoted_amount": amt, "source_ids": [sid] if sid else []})
                if tr in ("priced_separately", "excluded"):
                    peers = [p for n, p in peer_prices[c].items() if n != vb.name]
                    val, basis = adder_for(amt, peers)
                    if basis == "peer_median":
                        sid = book.add({"type": "computation", "description": f"median of {len([p for p in peers if p])} peer prices for '{scope_desc[c]}'"})
                    if val is None:
                        clar.append(f"{vb.name}: please state the price for '{scope_desc[c]}', which your offer excludes.")
                    adders.append({"scope": scope_desc[c], "amount": val, "basis": basis, "source_ids": [sid] if sid else []})
                elif tr == "not_mentioned":
                    clar.append(f"{vb.name}: please confirm whether '{scope_desc[c]}' is included in your price (not mentioned in your offer).")
            adder_total = sum(a["amount"] for a in adders if a["amount"])
            leveled = vb.quoted_total + adder_total

            conds = []
            if vb.validity_days is not None:
                sid = book.add(source_for_line("", vb.doc, vb.validity_line))
                conds.append({"category": "validity", "text": f"validity {vb.validity_days} days"
                              + (" (short)" if vb.validity_days < s.short_validity_days else ""), "source_ids": [sid]})
            if vb.warranty_months is not None:
                sid = book.add(source_for_line("", vb.doc, vb.warranty_line))
                below = spec_warranty is not None and vb.warranty_months < spec_warranty
                conds.append({"category": "warranty", "text": f"warranty {vb.warranty_months:g} months"
                              + (f", below {spec_warranty / 12:g}-year spec" if below else ""), "source_ids": [sid]})
            for c in vb.conditions:
                conds.append({"category": c["category"], "text": c["text"], "source_ids": [book.add(source_for_line("", vb.doc, c["line"]))]})
            if vb.taxes_extra is not None:
                conds.append({"category": "taxes", "text": "taxes extra; compared separately (BR-22)",
                              "source_ids": [book.add(source_for_line("", vb.doc, vb.taxes_extra))]})

            label = trust_labels.get(vb.name, "UNVERIFIED")
            vendors_out.append({
                "vendor": vb.name, "trust_label": label, "quoted_total": vb.quoted_total, "quoted_source_id": total_sid,
                "adders": adders, "leveled_total": leveled, "scope_treatment": lines, "conditions": conds, "anomalies": [],
                "delivery_weeks": vb.delivery_weeks, "validity_days": vb.validity_days,
            })
            ranking_in.append({"name": vb.name, "leveled_total": leveled, "delivery_weeks": vb.delivery_weeks,
                               "validity_days": vb.validity_days,
                               "eligible": label != "HIGH_RISK" and vb.name not in technical_gaps})

        if not any(trust_labels.values()):
            warnings.append("Vendor trust (A2) has not run; all vendors are shown as UNVERIFIED.")

        ranked = rank_vendors(ranking_in, s.tie_band_pct)
        rec, narrative = None, ""
        if ranked:
            win = ranked[0]
            runner = ranked[1] if len(ranked) > 1 else None
            gap = round((runner["leveled_total"] - win["leveled_total"]) / win["leveled_total"] * 100, 1) if runner else None
            wv = next(v for v in vendors_out if v["vendor"] == win["name"])
            watch = []
            for c in wv["conditions"]:
                if c["category"] == "validity" and "(short)" in c["text"]:
                    watch.append(f"{wv['validity_days']}-day validity")
                if c["category"] == "price_escalation":
                    watch.append("price-variation clause")
                if c["category"] == "warranty" and "below" in c["text"]:
                    watch.append("warranty below spec")
                if c["category"] == "payment_terms" and "advance" in c["text"]:
                    watch.append(c["text"])
            reason = "Lowest leveled price" + (f"; watch {' and '.join(watch)}" if watch else "")
            if win["name"] and trust_labels.get(win["name"]) is None:
                reason += ". Vendor trust not yet checked"
            rec = {"vendor": win["name"], "leveled_total": win["leveled_total"], "reason": reason, "runner_up_gap_pct": gap}
            others = [v for v in vendors_out if v["vendor"] != win["name"] and v["leveled_total"] is not None]
            parts = [f"{win['name']} has the lowest leveled price at {fmt_inr(win['leveled_total'])}"
                     + (f", {gap}% below the next bid." if gap is not None else ".")]
            for v in others:
                add = sum(a["amount"] or 0 for a in v["adders"])
                parts.append(f"{v['vendor']} quoted {fmt_inr(v['quoted_total'])}"
                             + (f" and is {fmt_inr(v['leveled_total'])} after adding {fmt_inr(add)} of excluded items." if add else f", leveled at {fmt_inr(v['leveled_total'])}."))
            if watch:
                parts.append("Watch: " + ", ".join(watch) + ".")
            narrative = " ".join(parts)
            allowed = [gap or 0.0, float(win["leveled_total"])] + [float(v["quoted_total"]) for v in vendors_out if v["quoted_total"]] \
                + [float(v["leveled_total"]) for v in vendors_out if v["leveled_total"]] \
                + [sum(a["amount"] or 0 for a in v["adders"]) for v in vendors_out] \
                + [float(v["validity_days"]) for v in vendors_out if v["validity_days"]]
            unsupported = verify_numbers(narrative, allowed)
            if unsupported:                      # numeric verifier (12.3): drop the narrative rather than show unverified numbers
                warnings.append(f"Narrative removed: unsupported numbers {unsupported}")
                narrative = ""
            if llm_on and narrative:             # step 10 with `a3.narrative`; the computed text is the fallback
                facts = parts + [f"Recommendation reason: {reason}."]
                narrative, r, w = llm_narrative(facts, narrative, run_id)
                llm_results += [r] if r else []
                warnings += [w] if w else []
            rec["narrative"] = narrative

        verified = [x for x in book.items if x.get("type") == "document"]
        frac = sum(x["verified"] for x in verified) / len(verified) if verified else 0.0
        conf = round(0.5 + 0.4 * frac - (0.1 if clar else 0.0), 2)
        status = "needs_human"                    # the award is always the user's decision
        handoff = "Award decision requires your confirmation."
        if not ranked:
            status, handoff, conf = "insufficient_data", "No eligible bid with a verified total price.", 0.0

        result = {"package_code": package_code, "currency": currency, "vendors": vendors_out, "recommended": rec,
                  "clarification_drafts": clar, "suspicious_content": suspicious}
        meta = RunMeta(latency_ms=int((time.perf_counter() - t0) * 1000))
        if llm_on:
            emails, r = llm_clarification_emails(clar, package_code, run_id)      # step 11 (0.3); the user sends them
            llm_results += r
            result["clarification_emails"] = emails
            low = {vb.name: vb.llm_low_confidence for vb in vbs if vb.llm_low_confidence}
            for v in vendors_out:                                                  # 11.2: disagreeing fields -> 0.5
                if v["vendor"] in low:
                    v["field_confidence"] = {f: 0.5 for f in low[v["vendor"]]}
            if llm_results and ranked:
                from app.trust.confidence import raw_confidence
                conf = min(conf, round(raw_confidence(agreement=min(agreements) if agreements else None, citations=frac,
                                                      method="llm", completeness=1.0 if not clar else 0.8), 2))
            if llm_results:
                meta = RunMeta(**{**router.merge_meta(llm_results, meta.model_dump()), "latency_ms": meta.latency_ms})
        summary = (f"Comparison ready. Recommended: {rec['vendor']} at {fmt_inr(rec['leveled_total'])}." if rec else "No comparison possible.")
        return Envelope(
            agent=self.agent_id, agent_version=self.version, run_id=run_id,
            subject={"type": "package", "id": package_code, "code": package_code},
            status=status, summary=summary, result=result, confidence=conf, confidence_band=band(conf),
            handoff_reason=handoff, sources=book.items, warnings=warnings,
            run_meta=meta,
        )
