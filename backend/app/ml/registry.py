"""Model registry (spec 13.3 step 6, 13.1, BR-70).

Layout (MODEL_REGISTRY_DIR, default models/):
  models/<name>/<version>/model.pkl (+ model_<q>.txt for LightGBM boosters) and model_card.json
  models/<name>/model.pkl + model_card.json  -> the *current* version (what agents load; admin edits this card)

Every saved version is also upserted into the `ml_models` table. A version is `active` only if it passed its
gate (when ML_GATE_ENFORCE=true). `load_model` refuses a model that is inactive, failed its gate, or was
switched off in `ml_models` (e.g. by the live monitor, 13.7); callers then use their rule/prior fallback."""
from __future__ import annotations

import hashlib
import json
import logging
import pickle
import shutil
from datetime import datetime, timezone
from pathlib import Path

from app.config import REPO_ROOT, get_settings

log = logging.getLogger("ml.registry")
_CACHE: dict[str, tuple[float, object, dict]] = {}


def models_dir() -> Path:
    p = Path(get_settings().model_registry_dir)
    return p if p.is_absolute() else REPO_ROOT / p


def _vkey(v: str) -> tuple:
    return tuple(int(x) for x in v.split("."))


def file_hash(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


_DB_READY: set[str] = set()


def _db():
    from sqlalchemy.orm import sessionmaker

    from app.db import get_engine, init_db
    url = get_settings().database_url
    if url not in _DB_READY:                 # create tables once per database (training may run before the API ever started)
        init_db()
        _DB_READY.add(url)
    return sessionmaker(get_engine(), expire_on_commit=False)()


def upsert_row(card: dict) -> None:
    """Mirror a model card into `ml_models` (never raises: the file registry stays authoritative for loading)."""
    try:
        from sqlalchemy import select

        from app.models import MlModel
        with _db() as db:
            row = db.scalar(select(MlModel).where(MlModel.name == card["name"], MlModel.version == card["version"]))
            if row is None:
                row = MlModel(name=card["name"], version=card["version"])
                db.add(row)
            row.task, row.dataset_hash, row.metrics = card.get("task"), card.get("data_hash"), _jsonable(card.get("metrics"))
            row.gate, row.passed_gate = _jsonable(card.get("gates")), bool(card.get("passed_gate"))
            row.artifact_key = card.get("artifact_key")
            row.model_card, row.active = _jsonable(card), bool(card.get("active"))
            if row.active:
                for other in db.scalars(select(MlModel).where(MlModel.name == card["name"], MlModel.version != card["version"])):
                    other.active = False
            db.commit()
    except Exception:
        log.exception("could not upsert ml_models row for %s", card.get("name"))


def _jsonable(o):
    return json.loads(json.dumps(o, default=float)) if o is not None else None


def save(name: str, version: str, artifact, card: dict, extra_files: dict[str, str] | None = None, make_current: bool | None = None) -> dict:
    """Write models/<name>/<version>/, register it, and make it current when it should be."""
    import numpy as np
    import sklearn
    vdir = models_dir() / name / version
    vdir.mkdir(parents=True, exist_ok=True)
    with open(vdir / "model.pkl", "wb") as fh:
        pickle.dump(artifact, fh)
    for fname, text in (extra_files or {}).items():
        (vdir / fname).write_text(text, encoding="utf-8")
    libs = {"scikit-learn": sklearn.__version__, "numpy": np.__version__}
    try:
        import lightgbm
        libs["lightgbm"] = lightgbm.__version__
    except ImportError:                                            # pragma: no cover
        pass
    enforce = get_settings().ml_gate_enforce
    card = {**card, "name": name, "version": version, "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "library_versions": libs, "seed": card.get("seed", 42),
            "artifact_key": f"{name}/{version}/model.pkl", "gate_enforced": enforce}
    card["active"] = bool(card["passed_gate"]) or not enforce
    (vdir / "model_card.json").write_text(json.dumps(card, indent=2, default=float), encoding="utf-8")
    upsert_row(card)
    cur = current_card(name)
    if make_current is None:
        # current = this version if it is active, or if nothing active is current yet
        # (re-saving the version that is already current always replaces it, so a stale card never stays live)
        make_current = card["active"] or cur is None or not cur.get("active") or cur.get("version") in (None, version)
    if make_current:
        set_current(name, version)
    return card


def versions(name: str) -> list[str]:
    d = models_dir() / name
    if not d.exists():
        return []
    return sorted((p.name for p in d.iterdir() if p.is_dir() and (p / "model_card.json").exists()), key=_vkey)


def version_card(name: str, version: str) -> dict:
    return json.loads((models_dir() / name / version / "model_card.json").read_text(encoding="utf-8"))


def current_card(name: str) -> dict | None:
    p = models_dir() / name / "model_card.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def set_current(name: str, version: str) -> None:
    src = models_dir() / name / version
    shutil.copyfile(src / "model.pkl", models_dir() / name / "model.pkl")
    shutil.copyfile(src / "model_card.json", models_dir() / name / "model_card.json")
    _CACHE.pop(name, None)


def set_active(name: str, active: bool, reason: str | None = None) -> dict:
    """Activate/deactivate the current version in both the card and `ml_models`. A failed-gate model cannot be
    activated (AC-AD-10). Admin endpoints should call this so the table and the files never disagree."""
    card = current_card(name)
    if card is None:
        raise KeyError(name)
    if active and not card.get("passed_gate") and get_settings().ml_gate_enforce:
        raise ValueError("This model failed its acceptance gate and cannot be activated.")
    card["active"] = active
    card["deactivated_reason"] = None if active else (reason or card.get("deactivated_reason"))
    for p in (models_dir() / name / "model_card.json", models_dir() / name / card["version"] / "model_card.json"):
        if p.exists():
            p.write_text(json.dumps(card, indent=2, default=float), encoding="utf-8")
    upsert_row(card)
    _CACHE.pop(name, None)
    return card


def _row_disabled(name: str, version: str) -> bool:
    try:
        from sqlalchemy import select

        from app.models import MlModel
        with _db() as db:
            row = db.scalar(select(MlModel).where(MlModel.name == name, MlModel.version == version))
            return row is not None and not row.active
    except Exception:
        return False


def load_model(name: str):
    """(model, card) only for an active, gate-passed model; else (None, card|None). Cached by card mtime."""
    p = models_dir() / name / "model_card.json"
    if not p.exists():
        return None, None
    card = json.loads(p.read_text(encoding="utf-8"))
    if not card.get("active") or (get_settings().ml_gate_enforce and not card.get("passed_gate")):
        return None, card
    if _row_disabled(name, card.get("version", "")):
        return None, card
    key = str(p.stat().st_mtime_ns) + str(models_dir())
    hit = _CACHE.get(name)
    if hit and hit[0] == key:
        return hit[1], card
    with open(models_dir() / name / "model.pkl", "rb") as fh:
        model = pickle.load(fh)
    _CACHE[name] = (key, model, card)
    return model, card


def sync_from_files() -> int:
    """Upsert every model version found on disk into `ml_models` (call at startup or after a deploy)."""
    n = 0
    d = models_dir()
    if not d.exists():
        return 0
    cur = {c["name"]: c for c in (current_card(x.name) for x in d.iterdir() if x.is_dir()) if c}
    for mdir in d.iterdir():
        for v in versions(mdir.name):
            c = version_card(mdir.name, v)
            cc = cur.get(mdir.name)
            if cc and cc.get("version") == v:
                c["active"] = cc.get("active")
            else:
                c["active"] = False
            upsert_row(c)
            n += 1
    return n
