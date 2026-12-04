"""Vision fallback for scanned pages (spec 10.2, A3 step 1).

A page that still has fewer than OCR_MIN_TEXT_CHARS_PER_PAGE characters after OCR is sent, as an image, to the
LLM_VISION model with the `parsing.vision_page` prompt. Only when VISION_FALLBACK_ENABLED and a VISION model is
available (LLM_MODE != off and a key, or a test transport). The router has no image input yet, so this module
renders the prompt with the router's own helpers, appends the image to the user message and logs the call the
same way `router.complete` does.

Lines returned by the model go through the same injection screen as text-layer lines, so instructions written on
a scanned page are flagged and kept out of every later LLM context (BR-23).
"""
from __future__ import annotations

import base64
import logging
import time

from app.config import get_settings

log = logging.getLogger("parsing.vision")


def enabled() -> bool:
    if not get_settings().vision_fallback_enabled:
        return False
    try:
        from app.llm import router
        return router.prompt_available("parsing.vision_page")
    except Exception:
        return False


def vision_page(png: bytes, page: int, filename: str, run_id: str | None = None):
    """Transcribe one page image. Returns (lines, llm_result | None); ([], None) when no model may be called or
    every candidate failed (the caller keeps the OCR text)."""
    from app.llm import costs, registry, router
    from app.llm.schemas import SCHEMAS
    if not enabled():
        return [], None
    pr = registry.get("parsing.vision_page")
    model_cls = SCHEMAS[pr.response_model]
    system, task = pr.render({"page": page, "filename": filename})
    params = {"temperature": pr.temperature, "top_p": get_settings().llm_top_p, "seed": get_settings().llm_seed}
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}
    for model in router.candidates(pr.role):
        messages = router.build_messages(system, task, None, model, model_cls.__name__)
        messages[-1] = {"role": "user", "content": [{"type": "text", "text": task}, image]}
        req_hash = router._input_hash(pr.key + "|" + model, [m if m["role"] == "system" else {"role": "user", "content": task}
                                                              for m in messages] + [{"image_sha": _sha(png)}])
        t0 = time.perf_counter()
        try:
            with router._slot(router._provider(model)):
                data, usage = (router._transport or router._litellm_transport)(model, messages, model_cls, params)
            if not isinstance(data, model_cls):
                data = model_cls.model_validate(data)
        except Exception as e:                                          # try the next candidate
            ms = int((time.perf_counter() - t0) * 1000)
            router._record(run_id, pr.name, pr.role, model, pr.version, pr.temperature, router.Usage(), ms, 0.0, req_hash, False, False,
                           f"{type(e).__name__}: {e}")
            log.warning("vision fallback on %s failed: %s", model, e)
            continue
        ms = int((time.perf_counter() - t0) * 1000)
        c = costs.cost(model, usage.tokens_in, usage.tokens_out, usage.cached_tokens)
        cid = router._record(run_id, pr.name, pr.role, model, pr.version, pr.temperature, usage, ms, c.usd, req_hash, True, False, None)
        res = router.LLMResult(data, model, pr.name, pr.version, pr.role, pr.temperature, usage.tokens_in, usage.tokens_out,
                               usage.cached_tokens, ms, c.usd, c.known, False, cid)
        return [l.strip() for l in data.lines if l and l.strip()], res
    return [], None


def _sha(b: bytes) -> str:
    import hashlib
    return hashlib.sha256(b).hexdigest()
