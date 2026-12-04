# 0001 Deterministic rules first; the LLM is optional and off by default

**Context.** The spec makes an LLM the reader (extraction, classification, answers) and rules the decider. The organisation has not yet approved an LLM provider, and its AI-use policy forbids sending company documents to unapproved external services.

**Decision.** Every agent has a deterministic path (rules, small local ML models, extractive answers) that meets the acceptance criteria on its own. All LLM calls go through `app/llm/router.py` and only happen when `LLM_MODE` is `cloud`, `local` or `hybrid` **and** the model's provider key is configured (or the model is local). `LLM_MODE` defaults to `off` in `.env.example` and `docker-compose.yml`. When a model is available, its output is used only after the trust layer verifies it (citations, numbers, no-fabrication guard); anything unverified is dropped and the deterministic result stands.

**Consequences.** The demo, tests and evaluation run with no key and no network. Turning on a provider is a configuration change, not a code change. Accuracy reported in `reports/` is for the deterministic path until golden fixtures are re-recorded against the approved model (ADR 0004).
