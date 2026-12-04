"""Prompt golden tests (spec 11.4, 19.1).

Each prompt version has fixtures in tests/prompts/fixtures/<prompt name>/*.json:
  {"version": "1.0", "variables": {...}, "sources": [{"id", "text", "file", "page", "lines"}],
   "response": {...model output...}, "expect": {"dotted.path": value}, "numbers_from_variables": bool}

IMPORTANT: no provider is approved for this deployment yet, so `response` holds hand-written expected
outputs, not recordings of a live model. The test therefore checks the contract around the model: the
prompt renders with exactly these variables, the response validates against the prompt's schema, the
expected fields hold, every quote in the response exists in the sources (citation verifier), and every
number in free text exists in the inputs (numeric verifier). When a provider is approved, re-record the
responses with `python -m scripts.record_prompts` (needs a key) and the same checks apply unchanged.

The run writes app/llm/prompts/golden_status.json; only versions marked "passed" can be pinned in the
admin console (ai.prompt_versions)."""
import json
from pathlib import Path

from app.llm import registry, router
from app.llm.router import Source, Usage
from app.trust.citations import match_score
from app.trust.numbers import numbers_in

FIX = Path(__file__).parent / "fixtures"


def _walk(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk(v, f"{path}[{i}]")
    else:
        yield path, obj


def _get(obj, dotted: str):
    for part in dotted.replace("]", "").replace("[", ".").split("."):
        obj = obj[int(part)] if part.isdigit() else (obj[part] if isinstance(obj, dict) else getattr(obj, part))
    return obj


def _run_case(name: str, case: dict) -> list[str]:
    problems: list[str] = []
    sources = [Source(**s) for s in case.get("sources", [])]
    with router.using_transport(lambda m, msgs, rm, p: (case["response"], Usage(100, 20))):
        import os
        prev = os.environ.get("LLM_MODE")
        os.environ["LLM_MODE"] = "cloud"
        try:
            res = router.complete(name, case["variables"], sources=sources, version=case["version"], cacheable=False)
        finally:
            os.environ["LLM_MODE"] = prev or "off"
    data = res.data.model_dump() if hasattr(res.data, "model_dump") else res.data
    for path, want in case.get("expect", {}).items():
        got = _get(data, path)
        if got != want:
            problems.append(f"{path}: expected {want!r}, got {got!r}")
    corpus = "\n".join(s.text for s in sources)
    for path, val in _walk(data):
        if path.rsplit(".", 1)[-1] in ("quote", "evidence_quote", "total_quote") and isinstance(val, str) and val:
            if not corpus or match_score(val, corpus) < 0.90:
                problems.append(f"{path}: quote not found in sources: {val!r}")
    allowed = numbers_in(corpus + " " + json.dumps(case["variables"]))
    for path, val in _walk(data):
        if isinstance(val, str) and path.rsplit(".", 1)[-1] in ("text", "answer", "body", "summary"):
            for n in numbers_in(val):
                if not any(abs(n - a) <= max(0.006 * abs(a), 0.006) for a in allowed):
                    problems.append(f"{path}: number {n:g} is not in the inputs")
    return problems


def test_every_prompt_version_passes_its_golden_fixtures():
    registry.reload()
    status: dict[str, str] = {}
    failures: dict[str, list[str]] = {}
    for name in registry.names():
        for ver in registry.versions(name):
            cases = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((FIX / name).glob("*.json"))] if (FIX / name).exists() else []
            cases = [c for c in cases if c.get("version") == ver]
            if not cases:
                status[f"{name}@{ver}"] = "failed"
                failures[f"{name}@{ver}"] = ["no golden fixtures"]
                continue
            probs = [f"{i}: {p}" for i, c in enumerate(cases) for p in _run_case(name, c)]
            status[f"{name}@{ver}"] = "failed" if probs else "passed"
            if probs:
                failures[f"{name}@{ver}"] = probs
    registry.GOLDEN_STATUS.write_text(json.dumps(status, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    registry.reload()
    assert not failures, json.dumps(failures, indent=2)
