"""A8 Alternatives (spec section 9, A8). Only products that exist as datasheets in the
library are ever returned (TT-14); each requirement verdict comes from the A4 rules engine."""
from __future__ import annotations

import re
import time

from app.agents.a4_submittal.agent import (ALIASES, Requirement, _decide_special, _label_of, _norm, extract_requirements,
                                           find_submittal_line, parse_value, requirements_for)
from app.agents.a5_lead_time.agent import benchmark_for
from app.agents.base import BaseAgent, Envelope, RunMeta, SourceBook, band
from app.parsing.pdf import ParsedDocument
from app.rules.submittal_rules import COMPLIES, MISSING, NEEDS_REVIEW, Verdict, decide, is_not_provided
from app.trust.citations import source_for_line

PRODUCT_OPERATORS = {"min", "max", "equals", "one_of_or_better", "equals_or_approved_equal"}


def datasheet_meta(doc: ParsedDocument) -> dict:
    meta = {}
    for ln in doc.clean_lines():
        m = re.match(r"^Product datasheet\s*[-–:]\s*(.+)$", ln.text, re.I)
        if m:
            meta["product"] = m.group(1).strip()
        for k in ("manufacturer", "category"):
            m = re.match(rf"^{k}\s*:\s*(.+)$", ln.text, re.I)
            if m:
                meta[k] = m.group(1).strip()
    return meta


# ------------------------------------------------------------------ LLM path (spec 9 A8 step 1, 11, 12)
_DS_CACHE: dict[str, dict] = {}          # document sha256 -> verified extraction (one call per datasheet)


def llm_datasheet(doc: ParsedDocument, run_id: str | None = None):
    """`a8.extract_datasheet`, once per datasheet (cached by the document's sha256). Only parameters whose quote is on
    a clean datasheet line and whose value is written on it are kept; product / manufacturer must pass the
    fabrication guard. Returns (extraction | None, llm_result | None)."""
    from app.llm import router
    from app.trust.fabrication import check_fields
    from app.trust.grounding import locate, page_sources, source_page, verified_in
    if not router.prompt_available("a8.extract_datasheet"):
        return None, None
    if doc.sha256 in _DS_CACHE:
        return _DS_CACHE[doc.sha256], None
    srcs = page_sources(doc)
    res = router.try_complete("a8.extract_datasheet", {}, sources=srcs, run_id=run_id)
    if res is None:
        return None, None
    corpus = "\n".join(x.text for x in srcs)
    out: dict = {"meta": {}, "params": []}
    for k in ("product_name", "manufacturer"):
        q = getattr(res.data, k)
        if q.value and q.quote and verified_in(q.quote, corpus) and verified_in(q.value, q.quote) and check_fields({k: q.value}, corpus).ok:
            out["meta"]["product" if k == "product_name" else k] = q.value.strip()
    for prm in res.data.parameters:
        line = locate(prm.quote, doc, source_page(prm.source_id))
        if line is None or (prm.value and not verified_in(prm.value, line.text)):
            continue
        out["params"].append((prm.parameter, line))
    _DS_CACHE[doc.sha256] = out
    return out, res


def _llm_hit(req: Requirement, ext: dict | None):
    """The datasheet line the model cited for this requirement's parameter (name matched by the same fuzzy rule)."""
    if not ext:
        return None
    from rapidfuzz import fuzz
    keys = [req.parameter] + ALIASES.get(req.parameter, [])
    best, score = None, 0.0
    for name, line in ext["params"]:
        sc = max(fuzz.token_set_ratio(_norm(name), _norm(k)) for k in keys)
        if sc > score:
            best, score = line, sc
    if best is None or score < 85:
        return None
    _, val = _label_of(best.text)
    return best, val or best.text


def evaluate(req: Requirement, ds: ParsedDocument, ext: dict | None = None) -> tuple[Verdict, object]:
    hit = _llm_hit(req, ext) or find_submittal_line(req, ds)
    if hit is None:
        return Verdict(MISSING, "not stated in datasheet"), None
    line, val = hit
    if req.operator == "equals_or_approved_equal":
        if is_not_provided(val):
            return Verdict(MISSING, "certificate not stated"), line
        v, _ = parse_value(req, val)
        return decide(req.operator, req.value, None, v, None), line
    if req.operator in ("min", "max", "equals", "one_of_or_better"):
        v, u = parse_value(req, val)
        return decide(req.operator, req.value, req.unit, v, u), line
    return _decide_special(req, val), line


class AlternativesAgent(BaseAgent):
    code, name, version = "A8", "alternatives", "1.0.0"

    def run(self, item_code: str, spec: ParsedDocument, library: list[tuple[ParsedDocument, dict]], category: str = "switchgear",
            bench_category: str = "MV switchgear", rating: str | None = "15kV") -> Envelope:
        t0 = time.perf_counter()
        book = SourceBook()
        # product requirements only: commercial terms (warranty, FAT, manuals) are not properties of a datasheet product
        run_id = self.new_run_id()
        from app.llm import router
        llm_on = router.prompt_available("a8.extract_datasheet")
        llm_results: list = []
        if llm_on:
            all_reqs, llm_results, _w = requirements_for(spec, run_id)
        else:
            all_reqs = extract_requirements(spec)[0]
        reqs = [r for r in all_reqs if r.operator in PRODUCT_OPERATORS and r.parameter.lower() != "warranty"]
        cands = []
        for doc, extra in library:
            meta = {**datasheet_meta(doc), **(extra or {})}
            if meta.get("category", "").lower() != category.lower():
                continue
            ext = None
            if llm_on:
                ext, r = llm_datasheet(doc, run_id)
                llm_results += [r] if r else []
                if ext:
                    meta = {**ext["meta"], **meta}          # rule-read header and library metadata win
            rows = []
            for r in reqs:
                v, line = evaluate(r, doc, ext)
                sid = book.add(source_for_line("", doc, line)) if line is not None else None
                rows.append({"req_code": r.code, "parameter": r.parameter, "spec": r.spec_text(), "verdict": v.verdict, "rule": v.rule,
                             "source_ids": [sid] if sid else [], "mandatory": r.mandatory})
            met = sum(x["verdict"] == COMPLIES for x in rows)
            mand_ok = all(x["verdict"] in (COMPLIES, NEEDS_REVIEW) for x in rows if x["mandatory"])
            gaps = [f"{x['parameter']}: {x['rule']}" for x in rows if x["verdict"] != COMPLIES]
            ds_sid = book.add({"type": "document", "filename": doc.filename, "description": "datasheet", "url": meta.get("source_url")})
            cands.append({"product": meta.get("product", doc.filename), "manufacturer": meta.get("manufacturer"),
                          "datasheet": doc.filename, "datasheet_source_id": ds_sid, "source_url": meta.get("source_url"),
                          "requirements_met": met, "requirements_total": len(rows), "all_mandatory_met": mand_ok,
                          "needs_review": [x["parameter"] for x in rows if x["verdict"] == NEEDS_REVIEW], "gaps": gaps, "checks": rows})
        cands.sort(key=lambda c: (not c["all_mandatory_met"], -c["requirements_met"], c["product"]))
        bm = benchmark_for(bench_category, rating)
        lead = None
        if bm:
            sid = book.add({"type": "benchmark", "description": f"{bm['benchmark_id']} {bm['category']} {bm['rating']}", "url": bm["source_url"]})
            lead = {"low_weeks": bm["low_weeks"], "typical_weeks": bm["typical_weeks"], "high_weeks": bm["high_weeks"],
                    "label": "category estimate - confirm with vendor", "source_ids": [sid]}
        qualifying = [c for c in cands if c["all_mandatory_met"]]
        if not cands or not qualifying:
            draft = {"subject": f"Request for equivalent products: {item_code}",
                     "body": "Dear supplier,\n\nPlease propose products equivalent to our specification (attached), with datasheets "
                             "and type-test certificates, and your current lead time.\n\nRegards"}
            msg = ("No verified alternatives in your library. Upload datasheets or ask vendors for equivalents." if not cands
                   else f"None of the {len(cands)} datasheet(s) meets all mandatory requirements.")
            return Envelope(agent=self.agent_id, agent_version=self.version, run_id=run_id,
                            subject={"type": "item", "id": item_code, "code": item_code}, status="insufficient_data", summary=msg,
                            result={"item_code": item_code, "alternatives": cands, "category_lead_time": lead, "request_draft": draft},
                            confidence=0.0 if not cands else 0.5, confidence_band="low", handoff_reason=msg, sources=book.items,
                            run_meta=self._meta(t0, llm_results))
        top = qualifying[0]
        summ = f"{len(qualifying)} of {len(cands)} datasheet product(s) meet all mandatory requirements; best: {top['product']} ({top['requirements_met']}/{top['requirements_total']})."
        conf = 0.8
        if llm_results:                                    # 12.5: model extraction, rule verdicts
            from app.trust.confidence import raw_confidence
            docs = [x for x in book.items if x.get("type") == "document" and "verified" in x]
            conf = min(conf, round(raw_confidence(citations=sum(x["verified"] for x in docs) / len(docs) if docs else None, method="llm",
                                                  completeness=top["requirements_met"] / max(1, top["requirements_total"])), 2))
        return Envelope(agent=self.agent_id, agent_version=self.version, run_id=run_id,
                        subject={"type": "item", "id": item_code, "code": item_code}, status="needs_human", summary=summ,
                        result={"item_code": item_code, "alternatives": cands, "category_lead_time": lead},
                        confidence=conf, confidence_band=band(conf), handoff_reason="Confirm technical equivalence and lead time with the vendor.",
                        sources=book.items, run_meta=self._meta(t0, llm_results))

    @staticmethod
    def _meta(t0: float, llm_results: list) -> RunMeta:
        meta = RunMeta(latency_ms=int((time.perf_counter() - t0) * 1000))
        if llm_results:
            from app.llm.router import merge_meta
            meta = RunMeta(**{**merge_meta(llm_results, meta.model_dump()), "latency_ms": meta.latency_ms})
        return meta
