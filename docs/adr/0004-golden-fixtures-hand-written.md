# 0004 Prompt golden fixtures are hand-written until a provider is approved

**Context.** Section 11.4 requires golden tests per prompt on "recorded fixtures". Recording needs a live model, and no provider is approved.

**Decision.** `tests/prompts/fixtures/<prompt>/*.json` hold hand-written expected responses. `tests/prompts/test_golden.py` checks the contract around the model: the prompt renders with exactly the given variables (StrictUndefined), the response validates against the prompt's Pydantic schema, expected fields hold, every quote exists in the sources, and every number in free text exists in the inputs. The run writes `app/llm/prompts/golden_status.json`; only "passed" versions can be pinned in the admin console. `scripts/record_prompts.py` re-records responses from the approved model, and refuses to run without an explicit flag because it sends fixture text to the provider.

**Consequences.** Golden tests prove the plumbing and verification, not model quality. Model quality is measured once fixtures are re-recorded and `make eval` runs with the provider on.
