"""Prompt registry (spec 11.4).

Prompts live in app/llm/prompts/<agent>/<name>.v<major>.<minor>.md with YAML front matter:
`name`, `role`, `temperature`, `response_model`, `owner`, `changelog`. The body has a `[system]` section and
a `[task]` section; documents are passed separately as <source> blocks (assembled by the router, so the
static part of the prompt comes first and can be cached by the provider, 11.5).

Templates are rendered with a sandboxed Jinja2 environment and StrictUndefined: a missing variable is an
error, never an empty string. The active version of each prompt is the one pinned in the admin console
(`ai.prompt_versions`), else the highest version. Only versions recorded as passing their golden tests in
`golden_status.json` (written by tests/prompts) can be pinned."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment

PROMPT_DIR = Path(__file__).parent / "prompts"
GOLDEN_STATUS = PROMPT_DIR / "golden_status.json"
_FILE = re.compile(r"^(?P<name>[a-z0-9_]+)\.v(?P<major>\d+)\.(?P<minor>\d+)\.md$")
_ENV = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False, keep_trailing_newline=False)
ROLES = ("REASONING", "EXTRACTION", "FAST", "VISION", "JUDGE")


@dataclass(frozen=True)
class Prompt:
    name: str                    # dotted: <agent>.<name>, e.g. a3.extract_bid
    version: str                 # "1.0"
    role: str
    temperature: float
    response_model: str | None
    owner: str
    changelog: tuple[str, ...]
    system: str
    task: str
    path: str = field(compare=False)

    @property
    def key(self) -> str:
        return f"{self.name}@{self.version}"

    def render(self, variables: dict) -> tuple[str, str]:
        return _ENV.from_string(self.system).render(**variables).strip(), _ENV.from_string(self.task).render(**variables).strip()


def _vkey(v: str) -> tuple[int, int]:
    a, b = v.split(".")
    return int(a), int(b)


def _parse(path: Path) -> Prompt:
    m = _FILE.match(path.name)
    if not m:
        raise ValueError(f"Prompt file name must be <name>.v<major>.<minor>.md: {path}")
    raw = path.read_text(encoding="utf-8")
    if not raw.startswith("---"):
        raise ValueError(f"Prompt {path} has no front matter")
    _, fm, body = raw.split("---", 2)
    meta = yaml.safe_load(fm) or {}
    for req in ("role", "temperature", "owner", "changelog"):
        if req not in meta:
            raise ValueError(f"Prompt {path}: front matter needs '{req}'")
    if meta["role"] not in ROLES:
        raise ValueError(f"Prompt {path}: role must be one of {ROLES}")
    sec = re.split(r"^\[(system|task)\]\s*$", body, flags=re.M)
    parts = {sec[i]: sec[i + 1].strip() for i in range(1, len(sec) - 1, 2)}
    if "system" not in parts or "task" not in parts:
        raise ValueError(f"Prompt {path}: needs [system] and [task] sections")
    agent = path.parent.name
    name = meta.get("name") or f"{agent}.{m['name']}"
    if name != f"{agent}.{m['name']}":
        raise ValueError(f"Prompt {path}: name '{name}' does not match its folder/file")
    return Prompt(name=name, version=f"{int(m['major'])}.{int(m['minor'])}", role=meta["role"],
                  temperature=float(meta["temperature"]), response_model=meta.get("response_model"), owner=str(meta["owner"]),
                  changelog=tuple(str(c) for c in meta["changelog"]), system=parts["system"], task=parts["task"], path=str(path))


@lru_cache
def _all() -> dict[str, dict[str, Prompt]]:
    out: dict[str, dict[str, Prompt]] = {}
    for p in sorted(PROMPT_DIR.glob("*/*.md")):
        pr = _parse(p)
        out.setdefault(pr.name, {})[pr.version] = pr
    return out


def reload() -> None:
    _all.cache_clear()
    golden_status.cache_clear()


def names() -> list[str]:
    return sorted(_all())


def versions(name: str) -> list[str]:
    return sorted(_all().get(name, {}), key=_vkey)


@lru_cache
def golden_status() -> dict[str, str]:
    """{"a3.extract_bid@1.0": "passed" | "failed"}"""
    if GOLDEN_STATUS.exists():
        return json.loads(GOLDEN_STATUS.read_text(encoding="utf-8"))
    return {}


def selectable(name: str, version: str) -> bool:
    return version in _all().get(name, {}) and golden_status().get(f"{name}@{version}") == "passed"


def _pinned(name: str) -> str | None:
    try:
        from app import runtime_config
        pins = runtime_config.get(None, "ai.prompt_versions") or {}
        return pins.get(name)
    except Exception:
        return None


def get(name: str, version: str | None = None) -> Prompt:
    vs = _all().get(name)
    if not vs:
        raise KeyError(f"No prompt named '{name}'")
    version = version or _pinned(name)
    if version and version in vs:
        return vs[version]
    return vs[max(vs, key=_vkey)]


def catalogue() -> list[dict]:
    """For the admin AI page: every prompt with its versions, golden status and the active one."""
    gs = golden_status()
    return [{"name": n, "active": get(n).version, "role": get(n).role,
             "versions": [{"version": v, "golden": gs.get(f"{n}@{v}", "not_run"), "changelog": list(_all()[n][v].changelog)}
                          for v in versions(n)]} for n in names()]
