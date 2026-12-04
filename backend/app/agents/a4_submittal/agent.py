"""A4 Submittal Check (spec section 9, A4).

Pipeline: extract requirements from the spec -> find each value in the
submittal (with a verified quote) -> rules engine decides every verdict ->
overall verdict (BR-30) -> schedule impact -> comment draft.

Extraction here is deterministic (regex + fuzzy label matching) behind the
`RequirementExtractor` / value-finder seams, so an LLM extractor can be
dropped in later without touching the verdict logic.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

import numpy as np
from rapidfuzz import fuzz

from app.agents.base import BaseAgent, Envelope, RunMeta, SourceBook, band
from app.config import get_settings, load_yaml
from app.parsing.pdf import Line, ParsedDocument
from app.rules.submittal_rules import (COMPLIES, DEVIATES, MISSING, NEEDS_REVIEW, Verdict, decide,
                                       is_not_provided, overall)
from app.trust.citations import source_for_line

_STD = re.compile(r"\b((?:IEC|IEEE|EN|IS|BS|UL|ANSI|NEMA)[\s-]*[A-Z]*[\s-]*\d[\d.\-]*(?:-\d+)?)", re.I)
_IP = re.compile(r"\bIP\s?\d[\dX]\b", re.I)
_NUMUNIT = re.compile(r"(-?\d[\d,]*\.?\d*)\s*(kV|V|kA|A|kVA|MVA|kW|MW|mm|in|years?|yrs?|months?|°?C|°?F|kg|t|dBA|%)(?![A-Za-z])")
_MODEL_TOKEN = re.compile(r"\b(?=[A-Z0-9/.\-]*\d)(?=[A-Z0-9/.\-]*[A-Z])[A-Z0-9][A-Z0-9/.\-]{3,}\b")

ALIASES = {
    "Type-test certificate": ["type test", "type tested", "type-test"],
    "Factory acceptance test": ["fat", "factory acceptance"],
    "O&M manuals": ["o&m", "o and m manuals", "operation and maintenance"],
}


@dataclass
class Requirement:
    code: str
    parameter: str
    operator: str
    value: str | None
    unit: str | None
    mandatory: bool
    line: Line
    extra: dict = field(default_factory=dict)

    def spec_text(self) -> str:
        sym = {"min": "≥", "max": "≤", "equals": "=", "one_of_or_better": "", "equals_or_approved_equal": ""}.get(self.operator, "")
        base = f"{sym} {self.value}{(' ' + self.unit) if self.unit else ''}".strip()
        if self.operator == "one_of_or_better":
            base += " or better"
        if self.operator == "equals_or_approved_equal":
            base += " or approved equal" + (", certificate required" if self.extra.get("certificate") else "")
        if self.operator == "boolean":
            base = "in scope" + (", witnessed" if self.extra.get("witness") else "")
        if self.operator == "presence" and self.extra.get("parts"):
            base = " + ".join(f"{n} {k}" for k, n in self.extra["parts"].items())
        return base


# ----------------------------------------------------------------------------
# Requirement extraction from the spec
# ----------------------------------------------------------------------------
_REQ_LINE = re.compile(r"^(\d+\.\d+)\s+(.*)$")
_MINMAX = re.compile(r"\b(minimum|at least|not less than|maximum|at most|not more than)\s+(\d[\d,]*\.?\d*)\s*(kV|V|kA|A|kVA|MVA|kW|MW|mm|in|years?|months?|°?C|°?F|kg|t|dBA|%)(?![A-Za-z])", re.I)


def extract_requirements(spec: ParsedDocument) -> tuple[list[Requirement], list[Line]]:
    """Returns (requirements, scope_lines). Scope-only lines (delivery, freight,
    spares, dates) are handed to A3 instead of being checked against a submittal."""
    reqs: list[Requirement] = []
    scope: list[Line] = []
    for ln in spec.clean_lines():
        m = _REQ_LINE.match(ln.text)
        if not m:
            continue
        code, body = m.group(1), m.group(2)
        label, _, rest = body.partition(":")
        low = body.lower()

        mm = _MINMAX.search(body)
        if mm:
            op = "min" if mm.group(1).lower() in ("minimum", "at least", "not less than") else "max"
            unit = mm.group(3)
            reqs.append(Requirement(code, label.strip(), op, mm.group(2).replace(",", ""), unit, True, ln))
        elif _IP.search(body) and "better" in low:
            reqs.append(Requirement(code, label.strip(), "one_of_or_better", _IP.search(body).group(0).upper().replace(" ", ""), None, True, ln))
        elif "type test" in low or "type-test" in low:
            std = _STD.search(body)
            reqs.append(Requirement(code, "Type-test certificate", "equals_or_approved_equal",
                                    re.sub(r"\s+", " ", std.group(1)).strip() if std else None, None, True, ln,
                                    {"certificate": "certificate" in low, "approved_equal": "approved equal" in low}))
        elif "factory acceptance" in low or re.search(r"\bfat\b", low):
            reqs.append(Requirement(code, "Factory acceptance test", "boolean", None, None, True, ln,
                                    {"witness": "witness" in low}))
        elif "o&m" in low:
            parts = {}
            for n, kind in re.findall(r"(\d+)\s+(hard|soft)", low):
                parts[kind] = int(n)
            reqs.append(Requirement(code, "O&M manuals", "presence", None, None, True, ln, {"parts": parts}))
        else:
            scope.append(ln)
    return reqs, scope


# ----------------------------------------------------------------------------
# Finding the value in the submittal
# ----------------------------------------------------------------------------
def _label_of(text: str) -> tuple[str, str]:
    label, sep, value = text.partition(":")
    return (label.strip(), value.strip()) if sep else ("", text.strip())


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9& ]+", " ", s.lower()).strip()


def find_submittal_line(req: Requirement, sub: ParsedDocument) -> tuple[Line, str] | None:
    keys = [req.parameter] + ALIASES.get(req.parameter, [])
    best, best_score = None, 0.0
    for ln in sub.clean_lines():
        label, value = _label_of(ln.text)
        if not label or not value:
            continue
        score = max(fuzz.token_set_ratio(_norm(label), _norm(k)) for k in keys)
        if score > best_score:
            best, best_score = (ln, value), score
    return best if best and best_score >= 85 else None


def parse_value(req: Requirement, value_text: str) -> tuple[str | None, str | None]:
    """Pull (value, unit) out of the submittal text for this requirement."""
    if req.operator in ("min", "max", "equals"):
        m = _NUMUNIT.search(value_text)
        return (m.group(1).replace(",", ""), m.group(2).lstrip("°")) if m else (value_text, None)
    if req.operator == "one_of_or_better":
        m = _IP.search(value_text)
        return (m.group(0).upper().replace(" ", ""), None) if m else (value_text, None)
    if req.operator == "equals_or_approved_equal":
        m = _STD.search(value_text)
        return (re.sub(r"\s+", " ", m.group(1)).strip() if m else value_text, None)
    return value_text, None


def _decide_special(req: Requirement, value_text: str) -> Verdict:
    low = value_text.lower()
    if req.operator == "equals_or_approved_equal":
        if req.extra.get("certificate") and is_not_provided(value_text):
            return Verdict(MISSING, "certificate 'to follow' counts as not provided (BR-31)")
        val, _ = parse_value(req, value_text)
        if _STD.search(value_text) is None:
            return Verdict(MISSING, "no standard stated")
        return decide("equals_or_approved_equal", req.value, None, val, None)
    if req.operator == "boolean":
        negated = re.search(r"\b(not included|excluded|not in (our )?scope|by others)\b", low)
        if is_not_provided(value_text) or negated or "included" not in low:
            return Verdict(MISSING if is_not_provided(value_text) else DEVIATES, "not stated as included")
        if req.extra.get("witness") and "witness" not in low:
            return Verdict(DEVIATES, "witnessing by purchaser not offered")
        return Verdict(COMPLIES, "included" + (" and purchaser may witness" if req.extra.get("witness") else ""))
    if req.operator == "presence":
        got = {}
        for n in re.findall(r"(\d+)\s+hard", low):
            got["hard"] = int(n)
        if "soft" in low:
            m = re.search(r"(\d+)\s+soft", low)
            got["soft"] = int(m.group(1)) if m else 1
        need = req.extra.get("parts", {})
        short = {k: (got.get(k, 0), n) for k, n in need.items() if got.get(k, 0) < n}
        if short:
            return Verdict(DEVIATES, "; ".join(f"{k}: {a} < {b}" for k, (a, b) in short.items()))
        return Verdict(COMPLIES, "; ".join(f"{k}: {got[k]} >= {n}" for k, n in need.items()))
    return Verdict(NEEDS_REVIEW, "unsupported requirement type")


# ----------------------------------------------------------------------------
# LLM path (spec 9 A4 steps 1, 2, 6; 11; 12). The model extracts and finds; the rules engine decides.
# ----------------------------------------------------------------------------
_SUPPORTED_OPS = {"min", "max", "equals", "one_of_or_better", "equals_or_approved_equal", "presence", "boolean"}


def _extra_for(op: str, text: str) -> dict:
    """The same qualifiers the rule extractor reads, taken from the verified spec line (never from the model)."""
    low = text.lower()
    if op == "equals_or_approved_equal":
        return {"certificate": "certificate" in low, "approved_equal": "approved equal" in low}
    if op == "boolean":
        return {"witness": "witness" in low}
    if op == "presence":
        return {"parts": {kind: int(n) for n, kind in re.findall(r"(\d+)\s+(hard|soft)", low)}}
    return {}


def llm_requirements(spec: ParsedDocument, run_id: str | None = None):
    """`a4.extract_requirements`. Each requirement is kept only if its quote is found on a clean spec line and its
    value is written on that line. Returns (requirements | None, llm_results, warnings)."""
    from app.llm import router
    from app.trust.grounding import locate, page_sources, source_page, verified_in
    from app.trust.numbers import numbers_in
    if not router.prompt_available("a4.extract_requirements"):
        return None, [], []
    res = router.try_complete("a4.extract_requirements", {}, sources=page_sources(spec), run_id=run_id)
    if res is None:
        return None, [], []
    out, warns = [], []
    for r in res.data.requirements:
        if r.operator not in _SUPPORTED_OPS:
            warns.append(f"Requirement {r.req_code}: operator '{r.operator}' is not supported by the rules engine; not checked automatically.")
            continue
        ln = locate(r.quote, spec, source_page(r.source_id))
        if ln is None:
            warns.append(f"Requirement {r.req_code}: quote not found in the spec; not used.")
            continue
        val = r.value
        if val is not None:
            if re.fullmatch(r"-?[\d,]*\.?\d+", val.strip()):
                ok = any(abs(float(val.replace(",", "")) - n) < 1e-6 for n in numbers_in(ln.text))
                val = val.replace(",", "").strip()
            else:
                ok = verified_in(val, ln.text)
            if not ok:
                warns.append(f"Requirement {r.req_code}: value '{val}' is not written in the clause; not used.")
                continue
        if r.operator == "one_of_or_better" and val:
            val = val.upper().replace(" ", "")
        unit = r.unit.lstrip("°") if r.unit else None
        mm = _MINMAX.search(ln.text)
        if unit and r.operator in ("min", "max") and mm:                     # unit as written on the line
            unit = mm.group(3)
        out.append(Requirement(r.req_code, r.parameter, r.operator, val, unit, r.mandatory, ln, _extra_for(r.operator, ln.text)))
    return (out or None), [res], warns


def _code_key(code: str) -> tuple:
    try:
        return tuple(int(x) for x in code.split("."))
    except ValueError:
        return (10 ** 6,)


def requirements_for(spec: ParsedDocument, run_id: str | None = None):
    """Requirements for A4 and A8: verified LLM requirements, plus any clause only the rules found.
    With no model this is exactly `extract_requirements`. Returns (requirements, llm_results, warnings)."""
    det, _ = extract_requirements(spec)
    llm, results, warns = llm_requirements(spec, run_id)
    if llm is None:
        return det, results, warns
    have = {r.code for r in llm}
    return sorted(llm + [r for r in det if r.code not in have], key=lambda r: _code_key(r.code)), results, warns


def llm_find_value(req: Requirement, sub: ParsedDocument, run_id: str | None = None):
    """`a4.find_value` over the 5 submittal lines most similar to the requirement. Returns ((line, value_text) | None,
    llm_result | None). None means "use the rule finder" (model unavailable, not found, or quote not verified)."""
    from app.llm import router
    from app.llm.router import Source
    from app.trust.grounding import verified_in
    if not router.prompt_available("a4.find_value"):
        return None, None
    keys = [req.parameter] + ALIASES.get(req.parameter, [])
    top = sorted(sub.clean_lines(), key=lambda l: -max(fuzz.token_set_ratio(_norm(l.text), _norm(k)) for k in keys))[:5]
    if not top:
        return None, None
    srcs = [Source(f"L{i + 1}", ln.text, file=sub.filename, page=ln.page, lines=str(ln.n)) for i, ln in enumerate(top)]
    res = router.try_complete("a4.find_value", {"req_code": req.code, "parameter": req.parameter, "requirement": req.spec_text()},
                              sources=srcs, run_id=run_id)
    if res is None or not res.data.found or not res.data.quote:
        return None, res
    fv = res.data
    idx = int(fv.source_id[1:]) - 1 if fv.source_id and fv.source_id[1:].isdigit() else -1
    cands = ([top[idx]] if 0 <= idx < len(top) else []) + top
    line = next((ln for ln in cands if verified_in(fv.quote, ln.text)), None)
    if line is None or (fv.value and not verified_in(fv.value, line.text)):
        return None, res
    _, value_text = _label_of(line.text)
    return (line, value_text or line.text), res


def llm_comment_email(item_code: str | None, vendor: str | None, ov: str, comments: list[str], run_id: str | None = None):
    """`a4.draft_comments` (0.3): cover email around the numbered comments. Rejected unless every comment is kept
    word for word and nothing new (model numbers, amounts, URLs) is added."""
    from app.llm import router
    from app.trust.fabrication import unsupported_tokens
    if not comments or not router.prompt_available("a4.draft_comments"):
        return None, None
    res = router.try_complete("a4.draft_comments", {"item_code": item_code or "", "vendor": vendor or "", "overall": ov,
                                                    "comments": comments}, run_id=run_id)
    if res is None:
        return None, None

    def ws(t: str) -> str:
        return re.sub(r"\s+", " ", t).strip()
    body = ws(res.data.body)
    if not all(ws(c) in body for c in comments) or unsupported_tokens(res.data.body, " ".join(comments) + f" {item_code} {vendor}"):
        return None, res
    return {"subject": res.data.subject, "body": res.data.body}, res


# ----------------------------------------------------------------------------
# Schedule impact
# ----------------------------------------------------------------------------
def resubmittal_days_p50(seed: int | None = None, n: int = 10000) -> int:
    s = get_settings()
    rng = np.random.default_rng(s.risk_random_seed if seed is None else seed)
    rev = load_yaml("risk.yaml")["vendor_revision_days"]
    vendor = rng.triangular(rev["min"], rev["mode"], rev["max"], n)
    review = rng.triangular(s.review_cycle_days_min, s.review_cycle_days_mode, s.review_cycle_days_max, n)
    return int(round(float(np.median(vendor + review))))


# ----------------------------------------------------------------------------
class SubmittalAgent(BaseAgent):
    code, name, version = "A4", "submittal_check", "1.0.0"

    def run(self, spec: ParsedDocument, submittal: ParsedDocument, item_code: str | None = None,
            category: str = "switchgear") -> Envelope:
        t0 = time.perf_counter()
        book = SourceBook()
        warnings: list[str] = []
        for d in (spec, submittal):
            for s in d.suspicious:
                warnings.append(f"{d.filename} page {s['page']} contains suspicious text ({s['reason']}); ignored.")

        run_id = self.new_run_id()
        from app.llm import router
        llm_on = router.prompt_available("a4.extract_requirements") or router.prompt_available("a4.find_value")
        llm_results: list = []
        if llm_on:
            reqs, llm_results, w = requirements_for(spec, run_id)
            warnings += w
        else:
            reqs, _scope = extract_requirements(spec)
        checks, mandatory, verified_flags = [], [], []
        for req in reqs:
            spec_sid = book.add(source_for_line("", spec, req.line))
            spec_ok = book.items[int(spec_sid[1:]) - 1]["verified"]
            hit = None
            if llm_on:
                hit, r = llm_find_value(req, submittal, run_id)
                llm_results += [r] if r else []
            hit = hit or find_submittal_line(req, submittal)
            sub_sid, sub_text, verdict = None, None, None
            if hit is None:
                verdict = Verdict(MISSING, "value not found in submittal")
            else:
                line, value_text = hit
                src = source_for_line("", submittal, line)
                sub_sid = book.add(src)
                if not src["verified"]:                      # never mark a value present without a verified quote
                    verdict, sub_sid = Verdict(MISSING, "value could not be verified against the page"), None
                else:
                    sub_text = value_text
                    if req.operator in ("min", "max", "equals", "one_of_or_better", "equals_or_approved_equal") and not (
                            req.operator == "equals_or_approved_equal" and req.extra.get("certificate")):
                        if is_not_provided(value_text):
                            verdict = Verdict(MISSING, f"'{value_text}' counts as not provided (BR-31)")
                        else:
                            val, unit = parse_value(req, value_text)
                            verdict = decide(req.operator, req.value, req.unit, val, unit)
                    else:
                        verdict = _decide_special(req, value_text)
            if not spec_ok:
                verdict = Verdict(NEEDS_REVIEW, "spec requirement could not be verified against its page")
            verified_flags.append(spec_ok and (hit is None or sub_sid is not None))
            mandatory.append(req.mandatory)
            checks.append({
                "req_code": req.code, "parameter": req.parameter, "operator": req.operator,
                "spec": req.spec_text(), "submittal": sub_text, "verdict": verdict.verdict, "rule": verdict.rule,
                "spec_source_id": spec_sid, "submittal_source_id": sub_sid,
            })

        counts = {k: sum(c["verdict"] == k for c in checks) for k in (COMPLIES, DEVIATES, MISSING, NEEDS_REVIEW)}
        ov = overall([c["verdict"] for c in checks], mandatory)

        # Items the spec / submittal do not cover (checklist from scope_templates.yaml)
        tpl = load_yaml("scope_templates.yaml").get(category, {})
        spec_text = " ".join(l.text.lower() for l in spec.clean_lines())
        not_in_spec = [p for p in tpl.get("typical_spec_parameters", []) if p.lower() not in spec_text]
        not_in_sub = []
        for f in tpl.get("required_submittal_fields", []):
            kw = re.split(r"[.(]", f["pattern"])[0].strip()
            lines = [l for l in submittal.clean_lines() if kw in l.text.lower()]
            if not any(_MODEL_TOKEN.search(l.text) for l in lines):
                not_in_sub.append(f["name"])

        est_days = resubmittal_days_p50() if ov == "REVISE_AND_RESUBMIT" else 0
        n_bad = counts[DEVIATES] + counts[MISSING]
        summary = (f"{counts[COMPLIES]} comply, {counts[DEVIATES]} deviate, {counts[MISSING]} missing"
                   + (f": revise and resubmit. Resubmittal adds about {est_days // 7}-{(est_days + 6) // 7 + 1} weeks." if ov == "REVISE_AND_RESUBMIT"
                      else (": engineer review needed." if ov == "APPROVED_AS_NOTED" else ": approved.")))

        comments = []
        for c in checks:
            if c["verdict"] in (DEVIATES, MISSING):
                s = book.items[int(c["spec_source_id"][1:]) - 1]
                where = f"submittal p.{book.items[int(c['submittal_source_id'][1:]) - 1]['page']}" if c["submittal_source_id"] else "not found in submittal"
                comments.append(f"{len(comments) + 1}. Clause {c['req_code']} ({c['parameter']}): spec requires {c['spec']}; "
                                f"{'submitted ' + str(c['submittal']) if c['submittal'] else 'nothing verifiable submitted'} ({where}). "
                                f"{c['verdict'].title()}. Please revise and resubmit. [spec p.{s['page']}]")

        frac = sum(verified_flags) / len(verified_flags) if verified_flags else 0.0
        conf = round(0.55 + 0.4 * frac, 2)          # uncalibrated heuristic until Phase 8 calibration
        if llm_results:                              # 12.5: extraction by model, verdicts by rules
            from app.trust.confidence import raw_confidence
            conf = min(conf, round(raw_confidence(citations=frac, method="llm", completeness=1.0 if reqs else 0.0), 2))
        status = "ok"
        handoff = None
        if not reqs:
            status, conf, handoff = "insufficient_data", 0.0, "No checkable requirements were found in the spec."
        elif counts[NEEDS_REVIEW]:
            status, conf, handoff = "needs_human", min(conf, 0.79), "One or more verdicts need an engineer's judgement."
        if conf < get_settings().confidence_review and status == "ok":
            status, handoff = "needs_human", "Extraction confidence is low."

        vendor = None
        for ln in submittal.clean_lines()[:3]:
            m = re.search(r"\s[-–]\s+([^-–]+)$", ln.text)
            if m:
                vendor = m.group(1).strip()
                break
        result = {"vendor": vendor, "overall": ov, "counts": counts, "checks": checks, "est_resubmittal_days_p50": est_days,
                  "not_in_spec": not_in_spec, "not_in_submittal": not_in_sub, "comment_draft": comments}
        meta = RunMeta(latency_ms=int((time.perf_counter() - t0) * 1000))
        if llm_on:
            email, r = llm_comment_email(item_code, vendor, ov, comments, run_id)
            llm_results += [r] if r else []
            result["comment_email"] = email
            if llm_results:
                meta = RunMeta(**{**router.merge_meta(llm_results, meta.model_dump()), "latency_ms": meta.latency_ms})
        return Envelope(
            agent=self.agent_id, agent_version=self.version, run_id=run_id,
            subject={"type": "submittal", "id": submittal.sha256[:16], "code": item_code, "filename": submittal.filename},
            status=status, summary=summary, result=result, confidence=conf, confidence_band=band(conf),
            handoff_reason=handoff, sources=book.items, warnings=warnings,
            run_meta=meta,
        )
