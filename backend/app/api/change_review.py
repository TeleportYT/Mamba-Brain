"""Change review: anyone on the team pastes a planned change and gets risk and impact from live state.

Read-only: the review reads the systems, it never changes them. Every submission is audited.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth.ad_ldap import Principal, current_user, require_engineer
from app.db import get_session
from app.engine import change_review as eng
from app.events import audit
from app.models import ChangeReview

router = APIRouter(prefix="/api/change-reviews", tags=["change-review"])
MAX_RUNNING = 3  # reviews in flight at once: each one reads every fabric


class ChangeIn(BaseModel):
    text: str = Field(min_length=10, max_length=20000)
    title: str = Field("", max_length=200)
    ticket: str = Field("", max_length=100)
    planned_at: datetime | None = None


def _out(row: ChangeReview, full: bool = True) -> dict:
    d = row.model_dump()
    if not full:
        d.pop("text", None)
        d.pop("review", None)
        d["findings"] = len((row.impact or {}).get("findings", []))
        d.pop("impact", None)
    return d


@router.post("")
async def create(body: ChangeIn, bg: BackgroundTasks, user: Principal = Depends(require_engineer),
                 session: AsyncSession = Depends(get_session)):
    running = (await session.exec(select(func.count()).select_from(ChangeReview).where(
        ChangeReview.status.in_(("analyzing", "reviewing"))))).one()  # type: ignore[attr-defined]
    if running >= MAX_RUNNING:
        raise HTTPException(429, f"{running} reviews are already running; try again in a minute")
    planned = body.planned_at
    if planned is not None and planned.tzinfo is None:
        from zoneinfo import ZoneInfo

        from app.config import get_settings

        planned = planned.replace(tzinfo=ZoneInfo(get_settings().tz)).astimezone(UTC)
    title = body.title.strip() or body.text.strip().splitlines()[0][:120]
    row = ChangeReview(title=title, text=body.text, ticket=body.ticket.strip(), planned_at=planned,
                       created_by=user.username)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    await audit(session, user.username, "change_review.create", str(row.id), ticket=row.ticket, title=title)
    bg.add_task(eng.run, row.id)
    return _out(row)


@router.get("")
async def list_reviews(limit: int = 30, _: Principal = Depends(current_user),
                       session: AsyncSession = Depends(get_session)):
    rows = (await session.exec(select(ChangeReview).order_by(ChangeReview.id.desc())  # type: ignore[union-attr]
                               .limit(max(1, min(limit, 100))))).all()
    return {"reviews": [_out(r, full=False) for r in rows]}


@router.get("/{review_id}")
async def get_review(review_id: int, _: Principal = Depends(current_user),
                     session: AsyncSession = Depends(get_session)):
    row = await session.get(ChangeReview, review_id)
    if row is None:
        raise HTTPException(404, "no such review")
    return _out(row)
