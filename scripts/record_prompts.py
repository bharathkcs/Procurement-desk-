"""Re-record golden prompt fixtures against a live model (spec 11.4).

    python scripts/record_prompts.py --i-understand-this-sends-fixture-text-to-the-provider [--prompt a3.extract_bid] [--write]

The fixtures in backend/tests/prompts/fixtures hold hand-written expected outputs because no provider is approved
yet. Once one is approved, this script sends each fixture's rendered prompt and sources to the configured model and
shows (or, with --write, stores) the live response in place of `response`. The `expect` checks, citation verifier
and numeric verifier in tests/prompts/test_golden.py then run on the recorded output unchanged.

Safety: it refuses to run unless ALL of these hold
  - LLM_MODE is not "off";
  - a provider key is configured for the role's model (or a local model is selected);
  - --i-understand-this-sends-fixture-text-to-the-provider is passed.
Fixture text is synthetic, but it still leaves the machine: get the provider approved first (org policy).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

FIX = ROOT / "backend" / "tests" / "prompts" / "fixtures"
ACK = "--i-understand-this-sends-fixture-text-to-the-provider"


def refuse(msg: str) -> int:
    print(f"record_prompts: refused - {msg}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(ACK, dest="ack", action="store_true", help="required: confirms fixture text is sent to the provider")
    ap.add_argument("--prompt", action="append", help="prompt name(s) to record (default: all with fixtures)")
    ap.add_argument("--write", action="store_true", help="store the live response in the fixture files")
    a = ap.parse_args(argv)

    from app.llm import registry, router
    from app.llm.router import Source
    if router.mode() == "off":
        return refuse("LLM_MODE is off. Set LLM_MODE=cloud|local|hybrid once a provider is approved.")
    if not a.ack:
        return refuse(f"pass {ACK} to confirm that fixture text will be sent to the model provider.")
    names = a.prompt or sorted(p.name for p in FIX.iterdir() if p.is_dir())
    missing = sorted({registry.get(n).role for n in names if not router.available(registry.get(n).role)})
    if missing:
        return refuse(f"no model with a configured key for role(s) {', '.join(missing)}.")

    failures = 0
    for name in names:
        for path in sorted((FIX / name).glob("*.json")):
            case = json.loads(path.read_text(encoding="utf-8"))
            if registry.get(name).role == "VISION":
                print(f"skip {name}/{path.name}: vision fixtures need a page image; record them by hand")
                continue
            try:
                res = router.complete(name, case["variables"], sources=[Source(**s) for s in case.get("sources", [])],
                                      version=case["version"], cacheable=False)
            except Exception as e:                                   # report and continue with the next fixture
                failures += 1
                print(f"FAIL {name}/{path.name}: {e}")
                continue
            live = res.data.model_dump() if hasattr(res.data, "model_dump") else res.data
            same = live == case["response"]
            print(f"{'same' if same else 'DIFF'} {name}/{path.name} ({res.model}, {res.tokens_in}+{res.tokens_out} tokens)")
            if not same and a.write:
                case["response"] = live
                case["recorded_with"] = res.model
                path.write_text(json.dumps(case, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Now run: cd backend && python -m pytest tests/prompts")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
