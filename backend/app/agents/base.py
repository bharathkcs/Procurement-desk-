"""Result envelope and base agent (spec 8.1, 8.2). Same JSON for REST, UI and MCP."""
from __future__ import annotations

import time
import uuid
from abc import ABC, abstractmethod
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.config import get_settings


class RunMeta(BaseModel):
    models: list[str] = Field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cached_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    temperature: float = 0.0
    prompt_versions: dict[str, str] = Field(default_factory=dict)


class Envelope(BaseModel):
    agent: str
    agent_version: str
    run_id: str
    subject: dict[str, Any]
    status: Literal["ok", "needs_human", "insufficient_data", "failed"]
    summary: str
    result: dict[str, Any]
    confidence: float
    confidence_band: Literal["high", "medium", "low"]
    handoff_reason: str | None = None
    sources: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    run_meta: RunMeta = Field(default_factory=RunMeta)


def band(confidence: float) -> str:
    """BR-60."""
    s = get_settings()
    if confidence >= s.confidence_auto:
        return "high"
    return "medium" if confidence >= s.confidence_review else "low"


class SourceBook:
    """Allocates S1, S2... ids and de-duplicates identical citations."""

    def __init__(self) -> None:
        self.items: list[dict] = []
        self._seen: dict[tuple, str] = {}

    def add(self, src: dict) -> str:
        key = (src.get("filename"), src.get("page"), src.get("line_start"), src.get("quote"), src.get("description"))
        if key in self._seen:
            return self._seen[key]
        sid = f"S{len(self.items) + 1}"
        self._seen[key] = sid
        self.items.append({**src, "id": sid})
        return sid


class BaseAgent(ABC):
    code: str
    name: str
    version: str = "1.0.0"

    @property
    def agent_id(self) -> str:
        return f"{self.code}_{self.name}"

    def new_run_id(self) -> str:
        return uuid.uuid4().hex

    def timed(self):
        return time.perf_counter()

    @abstractmethod
    def run(self, *args, **kwargs) -> Envelope: ...
