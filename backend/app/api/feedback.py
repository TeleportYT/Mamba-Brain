"""Feedback on The Watcher's answers.

An engineer rates an answer up or down. A thumbs down can say why and give the correct answer; that
correction is staged as a pending memory proposal, and once an admin approves it, it is indexed as team
knowledge that The Watcher retrieves next time. Nothing is tuned on it automatically and nothing leaves
on-prem. Admins see the ratings, the reasons and the tools behind the bad answers, and can export the
thumbs-down questions as a draft eval set of real questions from the team.
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth.ad_ldap import Principal, current_user, require_admin, require_engineer
from app.db import get_session
from app.events import audit, get_bus
from app.models import AnswerFeedback, ChatTurn, MemoryProposal, ProposalStatus, utcnow

router = APIRouter(prefix="/api")

REASONS = ("wrong_fact", "incomplete", "outdated", "not_useful", "slow", "other")
GAP_REASONS = ("incomplete", "outdated", "wrong_fact")
MIN_CORRECTION = 20  # same bar as a memory proposal


class FeedbackIn(BaseModel):
    rating: Literal["up", "down"]
    reason: str = ""
    comment: str = Field("", max_length=2000)
    correction: str = Field("", max_length=4000)


def tools_used(turn: ChatTurn) -> list[str]:
    return sorted({t["tool"] for t in (turn.trace or []) if isinstance(t, dict) and t.get("tool")})


def correction_text(fb: AnswerFeedback) -> str:
    answer = fb.answer.strip()
    if len(answer) > 600:
        answer = answer[:600] + " …"
    return (f"Correction from {fb.username} to an answer by The Watcher.\n\n"
            f"Question: {fb.question.strip()}\n\n"
            f"The Watcher answered: {answer}\n\n"
            f"Correct answer: {fb.correction.strip()}")


@router.post("/chat/turns/{turn_id}/feedback")
async def give_feedback(turn_id: int, body: FeedbackIn, user: Principal = Depends(require_engineer),
                        session: AsyncSession = Depends(get_session)):
    turn = await session.get(ChatTurn, turn_id)
    if not turn or turn.role != "assistant":
        raise HTTPException(404, "no such answer")
    if turn.username != user.username and not user.is_admin:
        raise HTTPException(403, "only the engineer who asked can rate this answer")
    if body.reason and body.reason not in REASONS:
        raise HTTPException(400, f"reason must be one of {', '.join(REASONS)}")
    correction = body.correction.strip()
    if correction and len(correction) < MIN_CORRECTION:
        raise HTTPException(400, f"a correction needs at least {MIN_CORRECTION} characters")
    if correction and body.rating == "up":
        raise HTTPException(400, "a correction goes with a thumbs down")

    question = (await session.exec(select(ChatTurn.content).where(
        ChatTurn.conversation_id == turn.conversation_id, ChatTurn.role == "user", ChatTurn.id < turn_id)
        .order_by(ChatTurn.id.desc()).limit(1))).first() or ""  # type: ignore[union-attr,operator]
    fb = (await session.exec(select(AnswerFeedback).where(AnswerFeedback.turn_id == turn_id,
                                                          AnswerFeedback.username == user.username))).first()
    if fb is None:
        fb = AnswerFeedback(turn_id=turn_id, conversation_id=turn.conversation_id, username=user.username,
                            rating=0, question=question, answer=turn.content, tools=tools_used(turn))
    fb.rating = 1 if body.rating == "up" else -1
    fb.reason = body.reason if fb.rating < 0 else ""
    fb.comment = body.comment.strip()
    fb.updated_at = utcnow()
    staged = False
    if fb.rating > 0:
        fb.correction = ""
    elif correction and correction != fb.correction:
        fb.correction = correction
        p = None
        if fb.proposal_id:  # still pending: replace the text rather than stage a second one
            p = await session.get(MemoryProposal, fb.proposal_id)
            if p and p.status != ProposalStatus.pending:
                p = None
        if p is None:
            p = MemoryProposal(submitted_by=user.username, source_client="answer-feedback",
                               session_id=turn.conversation_id, content="",
                               tags=["correction", "feedback", "kind:fact", "source:feedback"])
        p.content = correction_text(fb)
        session.add(p)
        await session.flush()
        fb.proposal_id = p.id
        staged = True
    session.add(fb)
    await session.commit()
    await session.refresh(fb)
    if staged:
        await get_bus().publish("memory.proposed", {"id": fb.proposal_id, "by": user.username})
    if fb.rating < 0 and fb.reason in GAP_REASONS:
        from app.engine import gaps

        g = await gaps.record(session, question, "thumbs_down", fb.comment[:400], user.username, turn_id)
        if g is not None and staged and g.status == "open":  # the correction is already teaching it
            p = await session.get(MemoryProposal, fb.proposal_id)
            if p is not None:
                p.tags = [*p.tags, f"gap:{g.id}"]
                g.status, g.proposal_id = "pending", p.id
                session.add_all([p, g])
                await session.commit()
    await audit(session, user.username, "answer.feedback", str(turn_id), rating=fb.rating, reason=fb.reason,
                correction=bool(fb.correction))
    return {"feedback": fb, "correction_staged": staged}


@router.get("/feedback")
async def list_feedback(rating: Literal["up", "down", "all"] = "down", limit: int = 100,
                        _: Principal = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    q = select(AnswerFeedback).order_by(AnswerFeedback.id.desc()).limit(max(1, min(limit, 500)))  # type: ignore[union-attr]
    if rating != "all":
        q = q.where(AnswerFeedback.rating == (1 if rating == "up" else -1))
    return (await session.exec(q)).all()


async def summary(session: AsyncSession, days: int = 30) -> dict:
    since = utcnow() - timedelta(days=days)
    rows = (await session.exec(select(AnswerFeedback).where(AnswerFeedback.updated_at >= since))).all()
    answers = (await session.exec(select(ChatTurn.id).where(ChatTurn.role == "assistant",
                                                            ChatTurn.created_at >= since))).all()
    up = sum(r.rating > 0 for r in rows)
    down = len(rows) - up
    tools: dict[str, Counter] = {}
    for r in rows:
        for t in r.tools or ["(no tool)"]:
            tools.setdefault(t, Counter())["up" if r.rating > 0 else "down"] += 1
    return {
        "days": days, "answers": len(answers), "rated": len(rows), "up": up, "down": down,
        "satisfaction": round(up / len(rows), 2) if rows else None,
        "reasons": dict(Counter(r.reason or "unspecified" for r in rows if r.rating < 0).most_common()),
        "corrections": sum(bool(r.correction) for r in rows),
        "by_tool": {t: dict(c) for t, c in sorted(tools.items(), key=lambda kv: -kv[1]["down"])},
    }


@router.get("/feedback/summary")
async def feedback_summary(days: int = 30, _: Principal = Depends(current_user),
                           session: AsyncSession = Depends(get_session)):
    return await summary(session, max(1, min(days, 365)))


@router.get("/feedback/eval-draft")
async def eval_draft(_: Principal = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    """Thumbs-down questions as a draft eval set in the backend/evals format. An engineer fills in `facts` (each a
    list of alternative strings a good answer must contain) from the correction, then runs it on-prem with
    `python -m app.evals --set <file>`. Questions the evals were never tuned on: real questions from the team."""
    rows = (await session.exec(select(AnswerFeedback).where(AnswerFeedback.rating < 0)
                               .order_by(AnswerFeedback.id.desc()))).all()  # type: ignore[union-attr]
    seen: set[str] = set()
    cases = []
    for r in rows:
        key = r.question.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        cases.append({"q": r.question.strip(), "facts": [], "wrong": [],
                      "note": f"feedback #{r.id} by {r.username}: {r.correction or r.comment or r.reason}"})
    return {"about": "DRAFT from thumbs-down answers. Fill in `facts` from each note before running it.",
            "questions": cases}
