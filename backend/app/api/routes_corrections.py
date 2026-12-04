"""User corrections (spec 8.4 USER_CORRECTION, 12.5): a user fixes a value an agent produced or used.

The correction is stored (it feeds evaluation/training later), then USER_CORRECTION goes through the outbox:
the conductor applies it where it is an input, marks the corrected result stale and re-runs what depends on it."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.common import own_project
from app.conductor.outbox import emit
from app.db import get_session
from app.deps import current_user
from app.models import AgentRun, Correction, Item, Package, User

router = APIRouter(prefix="/api/v1")

# tables a user may correct, and how to find the owning project of a row
_OWNED = {"items": Item, "packages": Package}


class CorrectionIn(BaseModel):
    project_id: str | None = None
    run_id: str | None = None
    object_table: str = Field(min_length=1, max_length=60, pattern=r"^[a-z_]+$")
    object_id: str = Field(min_length=1, max_length=64)
    field: str = Field(min_length=1, max_length=80, pattern=r"^[a-z_][a-z0-9_]*$")
    old_value: Any = None
    new_value: Any = None
    comment: str | None = Field(default=None, max_length=2000)


@router.post("/corrections", status_code=201)
def create_correction(body: CorrectionIn, user: User = Depends(current_user), db: Session = Depends(get_session)):
    run = db.get(AgentRun, body.run_id) if body.run_id else None
    if body.run_id and run is None:
        raise HTTPException(404, "Result not found.")
    pid = run.project_id if run else body.project_id
    model = _OWNED.get(body.object_table)
    obj = db.get(model, body.object_id) if model else None
    if obj is not None:
        if pid and pid != obj.project_id:
            raise HTTPException(422, "The corrected row does not belong to this project.")
        pid = obj.project_id
    if not pid:
        raise HTTPException(422, "Give the project_id or the run_id of the result you are correcting.")
    proj = own_project(db, user, pid)                   # 404 unless the user owns the project
    old = body.old_value
    if obj is not None and old is None and hasattr(obj, body.field):
        v = getattr(obj, body.field)
        old = v.isoformat() if hasattr(v, "isoformat") else v
    c = Correction(run_id=run.id if run else None, object_table=body.object_table, object_id=body.object_id, field=body.field,
                   old_value=old, new_value=body.new_value, user_id=user.id, comment=body.comment)
    db.add(c)
    db.flush()
    emit(db, "USER_CORRECTION", proj, correction_id=c.id, item_id=obj.id if isinstance(obj, Item) else None)
    db.commit()
    return {"id": c.id, "status": "queued"}


@router.get("/corrections")
def list_corrections(project_id: str, user: User = Depends(current_user), db: Session = Depends(get_session)):
    proj = own_project(db, user, project_id)
    runs = select(AgentRun.id).where(AgentRun.project_id == proj.id)
    items = select(Item.id).where(Item.project_id == proj.id)
    rows = db.scalars(select(Correction).where(Correction.run_id.in_(runs) | Correction.object_id.in_(items))
                      .order_by(Correction.created_at.desc()))
    return [{"id": c.id, "run_id": c.run_id, "object_table": c.object_table, "object_id": c.object_id, "field": c.field,
             "old_value": c.old_value, "new_value": c.new_value, "comment": c.comment, "created_at": c.created_at} for c in rows]
