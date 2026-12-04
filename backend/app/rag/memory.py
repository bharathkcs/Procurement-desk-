"""Ask-why conversation memory (spec 10.8).

The last 6 turns (3 question/answer pairs) go into the answer prompt; older turns are summarised with
`common.summarise_turns` (LLM_FAST) and kept on the session row. Without a model the summary is the list of
earlier questions only (nothing is paraphrased, so nothing can be invented). Memory never crosses projects:
a session row is bound to one user and one project and only its own messages are read."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AskMessage, AskSession

KEEP_TURNS = 6


def _turns(rows: list[AskMessage]) -> list[dict]:
    out: list[dict] = []
    for r in rows:
        out.append({"role": "user", "text": r.question})
        ans = (r.answer or {}).get("answer") if isinstance(r.answer, dict) else None
        if ans:
            out.append({"role": "assistant", "text": ans[:800]})
    return out


def history_for(db: Session, sess: AskSession) -> dict:
    rows = list(db.scalars(select(AskMessage).where(AskMessage.session_id == sess.id, AskMessage.project_id == sess.project_id,
                                                    AskMessage.user_id == sess.user_id).order_by(AskMessage.created_at)))
    turns = _turns(rows)
    recent, older = turns[-KEEP_TURNS:], turns[:-KEEP_TURNS]
    summary = None
    if older:
        summary = summarise(older)
        sess.summary = summary
    return {"summary": summary, "turns": recent}


def summarise(older: list[dict]) -> str:
    from app.llm import router
    res = router.try_complete("common.summarise_turns", {"turns": older})
    if res is not None:
        return res.data.text
    qs = [t["text"] for t in older if t["role"] == "user"]
    return "Earlier questions: " + "; ".join(q[:120] for q in qs)
