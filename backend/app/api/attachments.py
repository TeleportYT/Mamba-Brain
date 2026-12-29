"""Files attached to a conversation. The file is the raw request body (POST ?name=...), read and parsed at once, so
the answer says straight away whether The Watcher can read it."""

from __future__ import annotations

import re
import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth.ad_ldap import Principal, current_user
from app.config import get_settings
from app.db import get_session
from app.engine import attachments as att
from app.engine import cases
from app.events import audit, get_bus
from app.models import Attachment

router = APIRouter(prefix="/api/attachments", tags=["attachments"])

PREVIEW_LINES = 400
CONVERSATION = re.compile(r"[\w-]{1,64}")


async def _get(session: AsyncSession, aid: int, user: Principal, write: bool = False) -> Attachment:
    f = await session.get(Attachment, aid)
    if f is None:
        raise HTTPException(404, "no such file")
    if why := await cases.refusal(session, f.conversation_id, user, write):
        raise HTTPException(403, why)
    return f


@router.post("")
async def upload(request: Request, name: str, conversation_id: str = "", user: Principal = Depends(current_user),
                 session: AsyncSession = Depends(get_session)):
    conv = conversation_id or uuid.uuid4().hex
    if not CONVERSATION.fullmatch(conv):
        raise HTTPException(422, "bad conversation id")
    if why := await cases.refusal(session, conv, user):
        raise HTTPException(403, why)
    limit = get_settings().attachment_max_mb
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit * 1_000_000:
            raise HTTPException(413, f"{att.clean_name(name)} is over {limit} MB. Cut it down, or compress it (.gz).")
    try:
        f = await att.store(session, conv, name, bytes(data), user.username)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await audit(session, user.username, "attachment.add", str(f.id), kind=f.kind, bytes=f.size_bytes)
    if case := await cases.case_of(session, conv):
        await get_bus().publish("case.updated", {"id": case.id, "by": user.username})
    return att.public(f)


@router.get("/{aid}")
async def get_one(aid: int, find: str = "", from_line: int = 1, user: Principal = Depends(current_user),
                  session: AsyncSession = Depends(get_session)):
    """The file as The Watcher reads it (secrets blanked): a page of lines, or the lines matching `find`."""
    f = await _get(session, aid, user)
    text = await att.text_of(session, aid)
    lines = text.split("\n") if text else []
    if find.strip():
        low = find.strip().lower()
        hits = [i for i, x in enumerate(lines, 1) if low in x.lower()]
        rows = [{"n": i, "text": lines[i - 1][:2000]} for i in hits if i >= from_line][:PREVIEW_LINES]
        return {"file": att.public(f), "rows": rows, "matches": len(hits)}
    start = max(1, from_line)
    rows = [{"n": i, "text": x[:2000]} for i, x in enumerate(lines[start - 1:start - 1 + PREVIEW_LINES], start)]
    return {"file": att.public(f), "rows": rows, "matches": None}


@router.get("/{aid}/raw")
async def raw(aid: int, user: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    """The file itself. It may hold passwords the text view hides, so in a shared investigation it takes engineer
    level (or being the one who attached it); a picture is shown to everyone who can see the investigation."""
    f = await _get(session, aid, user)
    if f.kind != "image" and f.created_by != user.username and not user.at_least_engineer:
        raise HTTPException(403, "the original file may hold secrets: engineer level needed")
    if f.kind != "image":
        await audit(session, user.username, "attachment.download", str(aid))
    name = f.name if f.kind != "image" or f.name.lower().endswith(".png") else f.name.rsplit(".", 1)[0] + ".png"
    # always a download and never sniffed: a file somebody attached must not run as a page of this site
    return Response(await att.data_of(session, aid),
                    media_type="image/png" if f.kind == "image" else "application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
                             "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})


@router.delete("/{aid}")
async def remove(aid: int, user: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    f = await _get(session, aid, user, write=True)
    if f.created_by != user.username and not user.is_admin:
        raise HTTPException(403, "only the person who attached it, or an admin, can remove a file")
    conv, name = f.conversation_id, f.name
    await att.remove(session, [aid])
    await audit(session, user.username, "attachment.remove", str(aid), name=name)
    if case := await cases.case_of(session, conv):
        await get_bus().publish("case.updated", {"id": case.id, "by": user.username})
    return {"ok": True}
