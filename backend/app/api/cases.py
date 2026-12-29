"""Saved investigations: a chat with The Watcher that the team can open, continue and close with a conclusion.

Saving is a choice: a chat is private to its author until they save it here. Then everyone signed in can read it, and
engineers can ask in it, attach files, pin evidence, write notes, hand it over and close it. Pinned evidence is copied
from the saved answer on the server, never taken from the browser. Every step is audited."""

from __future__ import annotations

import uuid
from datetime import UTC
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import delete, func, or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth.ad_ldap import Principal, current_user, require_engineer
from app.db import get_session
from app.engine import attachments as att
from app.engine import cases as C
from app.events import audit, get_bus
from app.models import Attachment, Case, CaseItem, ChatTurn, MemoryProposal, User, utcnow

router = APIRouter(prefix="/api/cases", tags=["investigations"])


class CaseIn(BaseModel):
    conversation_id: str = Field("", max_length=64)  # empty = start with an empty investigation
    title: str = Field("", max_length=200)
    summary: str = Field("", max_length=4000)


class CasePatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=200)
    summary: str | None = Field(None, max_length=4000)
    owner: str | None = Field(None, min_length=1, max_length=100)
    conclusion: str | None = Field(None, max_length=20_000)
    conclusion_was: str | None = None  # what the writer started from: a colleague's newer text is not overwritten
    status: Literal["open", "closed"] | None = None
    teach: bool = False  # with status=closed: also propose the conclusion as team knowledge


class ItemIn(BaseModel):
    text: str = Field("", max_length=8000)  # a note ...
    turn_id: int | None = None  # ... or evidence: which answer
    ref: str = Field("", max_length=8)  # and which of its citations


async def _case(session: AsyncSession, cid: int) -> Case:
    case = await session.get(Case, cid)
    if case is None:
        raise HTTPException(404, "no such investigation")
    return case


async def _touch(session: AsyncSession, case: Case, user: Principal) -> None:
    case.updated_at = utcnow()
    session.add(case)
    await session.commit()
    await session.refresh(case)
    await get_bus().publish("case.updated", {"id": case.id, "by": user.username})


@router.get("")
async def list_cases(status: Literal["open", "closed", "all"] = "open", mine: bool = False, q: str = "",
                     limit: int = 100, user: Principal = Depends(current_user),
                     session: AsyncSession = Depends(get_session)):
    query = select(Case).order_by(Case.updated_at.desc()).limit(max(1, min(limit, 300)))  # type: ignore[attr-defined]
    if status != "all":
        query = query.where(Case.status == status)
    if mine:
        query = query.where(or_(Case.owner == user.username, Case.created_by == user.username))
    if q.strip():
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"
        said = select(ChatTurn.conversation_id).where(ChatTurn.content.ilike(like, escape="\\"))  # type: ignore[attr-defined]
        query = query.where(or_(*(c.ilike(like, escape="\\") for c in (Case.title, Case.summary, Case.conclusion)),  # type: ignore[attr-defined]
                                Case.conversation_id.in_(said)))  # type: ignore[attr-defined]
    rows = (await session.exec(query)).all()
    convs = [c.conversation_id for c in rows]
    asked = dict((await session.exec(select(ChatTurn.conversation_id, func.count()).where(
        ChatTurn.conversation_id.in_(convs), ChatTurn.role == "user").group_by(ChatTurn.conversation_id))).all())  # type: ignore[attr-defined]
    files = dict((await session.exec(select(Attachment.conversation_id, func.count()).where(
        Attachment.conversation_id.in_(convs)).group_by(Attachment.conversation_id))).all())  # type: ignore[attr-defined]
    counts = dict((await session.exec(select(Case.status, func.count()).group_by(Case.status))).all())
    return {"cases": [c.model_dump(exclude={"conclusion"}) | {"questions": asked.get(c.conversation_id, 0),
                                                              "files": files.get(c.conversation_id, 0)} for c in rows],
            "counts": {"open": counts.get("open", 0), "closed": counts.get("closed", 0)}}


@router.post("")
async def create(body: CaseIn, user: Principal = Depends(require_engineer),
                 session: AsyncSession = Depends(get_session)):
    conv = body.conversation_id or uuid.uuid4().hex
    title = body.title.strip()
    if body.conversation_id:
        if (existing := await C.case_of(session, conv)) is not None:
            return existing
        who = await C.owners(session, conv)
        if not who:
            raise HTTPException(404, "nothing has been asked in this conversation yet")
        if who != {user.username}:
            raise HTTPException(403, "only the person who asked can save this conversation")
        if not title:
            first = (await session.exec(select(ChatTurn.content).where(
                ChatTurn.conversation_id == conv, ChatTurn.role == "user")
                .order_by(ChatTurn.id).limit(1))).first()  # type: ignore[arg-type]
            title = C.default_title(first or "")
    elif not title:
        raise HTTPException(422, "give the investigation a title")
    case = Case(conversation_id=conv, title=title, summary=body.summary.strip(), owner=user.username,
                created_by=user.username)
    await _touch(session, case, user)
    await audit(session, user.username, "case.create", str(case.id), from_chat=bool(body.conversation_id))
    await session.refresh(case)
    return case


@router.get("/{cid}")
async def get_case(cid: int, _: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    case = await _case(session, cid)
    turns = (await session.exec(select(ChatTurn).where(ChatTurn.conversation_id == case.conversation_id)
                                .order_by(ChatTurn.id))).all()  # type: ignore[arg-type]
    people = (await session.exec(select(User.username).where(User.role != "viewer").order_by(User.username))).all()
    proposal = await session.get(MemoryProposal, case.proposal_id) if case.proposal_id else None
    return {"case": case.model_dump() | {"proposal_status": proposal.status if proposal else ""},
            "turns": [t.model_dump(exclude={"trace", "conversation_id"}) for t in turns],
            "files": [att.public(f) for f in await att.files_of(session, case.conversation_id)],
            "items": await C.items_of(session, cid), "people": people}


@router.patch("/{cid}")
async def update(cid: int, body: CasePatch, user: Principal = Depends(require_engineer),
                 session: AsyncSession = Depends(get_session)):
    case = await _case(session, cid)
    if case.status == "closed" and body.status != "open":
        raise HTTPException(409, "this investigation is closed: reopen it first")
    if body.conclusion is not None:
        if body.conclusion_was is not None and body.conclusion_was != case.conclusion:
            raise HTTPException(409, "a colleague changed the conclusion while you were writing. Copy your text, "
                                     "reload, and merge the two.")
        case.conclusion = body.conclusion.strip()
    for k in ("title", "summary", "owner"):
        if (v := getattr(body, k)) is not None:
            if k != "summary" and not v.strip():
                raise HTTPException(422, f"the {k} can't be empty")
            setattr(case, k, v.strip())
    staged = False
    if body.status == "closed" and case.status != "closed":
        if not case.conclusion:
            raise HTTPException(422, "write a conclusion before closing, even if it is that the cause was not found")
        if body.teach:
            from app.engine import learning

            try:
                p = await learning.stage(session, f"{case.title}\n\n{case.conclusion}", "lesson", "taught",
                                         user.username, [f"case:{cid}"])
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            case.proposal_id, staged = p.id, True
        case.status, case.closed_by, case.closed_at = "closed", user.username, utcnow()
    elif body.status == "open" and case.status == "closed":
        case.status, case.closed_by, case.closed_at = "open", "", None
    await _touch(session, case, user)
    if staged:
        await get_bus().publish("memory.proposed", {"id": case.proposal_id, "by": user.username})
    changed = sorted(body.model_dump(exclude_none=True, exclude={"conclusion_was", "teach"}))
    await audit(session, user.username, "case.update", str(cid), changed=changed, owner=case.owner, status=case.status)
    await session.refresh(case)
    return case


@router.post("/{cid}/draft-conclusion")
async def draft(cid: int, _: Principal = Depends(require_engineer), session: AsyncSession = Depends(get_session)):
    """The Watcher's first version, for a person to edit. Nothing is saved."""
    case = await _case(session, cid)
    try:
        text = await C.draft_conclusion(session, case)
    except Exception as exc:
        from app.engine.reasoning import _llm_error

        C.log.warning("drafting a conclusion failed: %r", exc)
        raise HTTPException(502, f"The Watcher could not write a draft: {_llm_error(exc)}") from exc
    if not text:
        raise HTTPException(503, "no language model is connected, so there is nobody to write a draft")
    return {"text": text}


@router.post("/{cid}/items")
async def add_item(cid: int, body: ItemIn, user: Principal = Depends(require_engineer),
                   session: AsyncSession = Depends(get_session)):
    case = await _case(session, cid)
    if case.status == "closed":
        raise HTTPException(409, "this investigation is closed: reopen it first")
    if body.turn_id is None:
        if not body.text.strip():
            raise HTTPException(422, "the note is empty")
        item = CaseItem(case_id=cid, text=body.text.strip(), created_by=user.username)
    else:
        turn = await session.get(ChatTurn, body.turn_id)
        if turn is None or turn.conversation_id != case.conversation_id:
            raise HTTPException(404, "that answer is not in this investigation")
        cite = next((c for c in turn.citations or [] if c.get("ref") == body.ref), None)
        if cite is None:
            raise HTTPException(404, "that answer has no such evidence")
        had = (await session.exec(select(CaseItem).where(CaseItem.case_id == cid, CaseItem.turn_id == turn.id,
                                                         CaseItem.ref == body.ref))).first()
        if had is not None:
            return had
        at = turn.created_at if turn.created_at.tzinfo else turn.created_at.replace(tzinfo=UTC)
        item = CaseItem(case_id=cid, kind="evidence", text=str(cite.get("body", "")), title=str(cite.get("title", "")),
                        ref=body.ref, turn_id=turn.id, seen_at=at, created_by=user.username,
                        cite={"kind": cite.get("kind", "live"), "source": cite.get("source") or {}})
    session.add(item)
    await session.flush()
    await _touch(session, case, user)
    await audit(session, user.username, f"case.{item.kind}", str(cid), item=item.id)
    await session.refresh(item)
    return item


@router.delete("/{cid}/items/{item_id}")
async def remove_item(cid: int, item_id: int, user: Principal = Depends(require_engineer),
                      session: AsyncSession = Depends(get_session)):
    case = await _case(session, cid)
    item = await session.get(CaseItem, item_id)
    if item is None or item.case_id != cid:
        raise HTTPException(404, "not found")
    if case.status == "closed":
        raise HTTPException(409, "this investigation is closed: reopen it first")
    if item.kind == "note" and item.created_by != user.username and not user.is_admin:
        raise HTTPException(403, "only its author or an admin can remove a note")
    await session.delete(item)
    await _touch(session, case, user)
    await audit(session, user.username, "case.item.remove", str(cid), item=item_id)
    return {"ok": True}


@router.delete("/{cid}")
async def unsave(cid: int, user: Principal = Depends(require_engineer), session: AsyncSession = Depends(get_session)):
    """Undo saving: the notes and pins go, the chat is its author's again. Not once colleagues have worked in it."""
    case = await _case(session, cid)
    others = await C.owners(session, case.conversation_id) | {i.created_by for i in await C.items_of(session, cid)}
    if not user.is_admin and (case.created_by != user.username or others - {user.username}):
        raise HTTPException(403, "only an admin can remove an investigation that colleagues have worked in"
                            if case.created_by == user.username else "only its creator or an admin can remove it")
    await session.exec(delete(CaseItem).where(CaseItem.case_id == cid))  # type: ignore[arg-type]
    await session.delete(case)
    await session.commit()
    await audit(session, user.username, "case.remove", str(cid), title=case.title)
    await get_bus().publish("case.updated", {"id": cid, "by": user.username, "removed": True})
    return {"ok": True}
