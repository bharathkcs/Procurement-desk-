"""Model costs (spec 11.6) from config/model_costs.yaml. Prices are never guessed: a model with no
entered price yields cost 0 with `known=False`, and the Settings page says so."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from app.config import REPO_ROOT, get_settings


@lru_cache
def _table() -> dict:
    p = Path(get_settings().model_cost_table)
    p = p if p.is_absolute() else REPO_ROOT / p
    if not p.exists():
        return {"models": {}, "free_prefixes": ["ollama/", "ollama_chat/", "mock/"]}
    with open(p, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def reload() -> None:
    _table.cache_clear()


@dataclass
class Cost:
    usd: float
    known: bool


def is_free(model: str) -> bool:
    return any(model.startswith(p) for p in _table().get("free_prefixes", []))


def price(model: str) -> dict | None:
    row = (_table().get("models") or {}).get(model)
    if not row or row.get("input") is None or row.get("output") is None:
        return None
    return row


def cost(model: str, tokens_in: int, tokens_out: int, cached_tokens: int = 0) -> Cost:
    if is_free(model):
        return Cost(0.0, True)
    row = price(model)
    if row is None:
        return Cost(0.0, False)
    cached_rate = row.get("cached_input") if row.get("cached_input") is not None else row["input"]
    fresh = max(tokens_in - cached_tokens, 0)
    usd = (fresh * row["input"] + cached_tokens * cached_rate + tokens_out * row["output"]) / 1_000_000
    return Cost(round(usd, 6), True)


def status() -> list[dict]:
    """For GET /settings/models and the admin AI page."""
    return [{"model": m, "priced": price(m) is not None} for m in (_table().get("models") or {})]
