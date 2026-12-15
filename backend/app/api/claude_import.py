"""Import from Claude Code (Sources page): preview, stage, and approve skills and memory facts.

Engineers and admins preview and stage an import; only admins approve. Facts become ordinary learned knowledge
(MemoryProposal, source `claude-code`), so they also show in the Memory review and on Brain > Learned once
approved. Skills are stored in the database (ImportedSkill) and used once approved. Every step is audited.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app import claude_import as ci
from app.auth.ad_ldap import Principal, require_admin, require_engineer
from app.db import get_session
from app.events import audit, get_bus
from app.models import ImportedSkill, MemoryProposal, ProposalStatus

router = APIRouter(prefix="/api/claude-import", tags=["claude-import"])


class FileIn(BaseModel):
    path: str
    content: str


class PreviewIn(BaseModel):
    files: list[FileIn] = Field(default_factory=list)


class StageIn(PreviewIn):
    skills: list[str] = Field(default_factory=list)  # skill names to stage
    facts: list[int] = Field(default_factory=list)  # fact idx from the preview
    confidence: str = "observed"
    applies_to: list[str] = Field(default_factory=list)


class DecideIn(BaseModel):
    ids: list[int]
    decision: str  # approve | reject
    note: str = ""


def _files(body: PreviewIn) -> list[dict[str, Any]]:
    return [f.model_dump() for f in body.files]


@router.post("/preview")
async def preview(body: PreviewIn, _: Principal = Depends(require_engineer),
                  session: AsyncSession = Depends(get_session)):
    try:
        p = await ci.preview(session, _files(body))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {k: v for k, v in p.items() if not k.startswith("_")}


@router.post("/stage")
async def stage(body: StageIn, user: Principal = Depends(require_engineer),
                session: AsyncSession = Depends(get_session)):
    from app.engine import learning

    if body.confidence not in learning.CONFIDENCE:
        raise HTTPException(422, f"confidence must be one of {', '.join(learning.CONFIDENCE)}")
    try:
        p = await ci.preview(session, _files(body))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    batch = datetime.now(UTC).strftime("%Y%m%d-%H%M") + "-" + uuid.uuid4().hex[:4]
    want_skills = set(body.skills)
    staged_skills, skipped = [], []
    for s in p["_skills"]:
        if s.name not in want_skills:
            continue
        if s.error:
            skipped.append(f"{s.name}: {s.error}")
            continue
        live = ImportedSkill.status.in_(["pending", "approved"])  # type: ignore[attr-defined]
        same = (await session.exec(select(ImportedSkill).where(ImportedSkill.sha256 == s.sha256, live))).first()
        if same:
            skipped.append(f"{s.name}: this exact version is already {same.status}")
            continue
        session.add(ImportedSkill(name=s.name, description=s.description, body=s.body, files=s.files,
                                  warnings=s.warnings, sha256=s.sha256, batch=batch, uploaded_by=user.username))
        staged_skills.append(s.name)
    await session.commit()
    want_facts = set(body.facts)
    staged_facts = 0
    for f in p["_facts"]:
        if f.idx not in want_facts or f.duplicate:
            continue
        try:
            await learning.stage(session, f.text, f.kind, ci.SOURCE, user.username,
                                 [f"import:{batch}", f"file:{f.file.rsplit('/', 1)[-1]}"[:60]],
                                 confidence=body.confidence, applies_to=body.applies_to)
            staged_facts += 1
        except ValueError as exc:
            skipped.append(f"fact {f.idx}: {exc}")
    await audit(session, user.username, "claude_import.staged", batch, skills=staged_skills, facts=staged_facts,
                files=p["files"])
    if staged_facts:
        await get_bus().publish("memory.proposed", {"by": user.username, "count": staged_facts})
    return {"batch": batch, "skills": staged_skills, "facts": staged_facts, "skipped": skipped}


def _skill_view(r: ImportedSkill, full: bool = False) -> dict[str, Any]:
    out = {"id": r.id, "name": r.name, "description": r.description, "files": sorted(r.files),
           "warnings": r.warnings, "status": r.status, "uploaded_by": r.uploaded_by,
           "created_at": r.created_at.isoformat() if r.created_at else None, "decided_by": r.decided_by,
           "decided_at": r.decided_at.isoformat() if r.decided_at else None, "note": r.note,
           "chars": len(r.body)}
    out["body"] = r.body if full else r.body[:600]
    if full:
        out["file_texts"] = {k: v[:6000] for k, v in r.files.items()}
    return out


@router.get("/skills")
async def list_skills(status: str = "pending", _: Principal = Depends(require_engineer),
                      session: AsyncSession = Depends(get_session)):
    rows = (await session.exec(select(ImportedSkill).where(ImportedSkill.status == status)
                               .order_by(ImportedSkill.name))).all()  # type: ignore[arg-type]
    return {"skills": [_skill_view(r) for r in rows]}


@router.get("/skills/{sid}")
async def get_skill(sid: int, _: Principal = Depends(require_engineer), session: AsyncSession = Depends(get_session)):
    r = await session.get(ImportedSkill, sid)
    if r is None:
        raise HTTPException(404, "no such imported skill")
    return _skill_view(r, full=True)


@router.post("/skills/decide")
async def decide_skills(body: DecideIn, admin: Principal = Depends(require_admin),
                        session: AsyncSession = Depends(get_session)):
    if body.decision not in ("approve", "reject"):
        raise HTTPException(422, "decision: approve | reject")
    now, n = datetime.now(UTC), 0
    for sid in body.ids:
        r = await session.get(ImportedSkill, sid)
        if r is None:
            continue
        if body.decision == "approve":
            for old in (await session.exec(select(ImportedSkill).where(ImportedSkill.name == r.name,
                                                                       ImportedSkill.status == "approved"))).all():
                if old.id != r.id:
                    old.status = "replaced"
                    session.add(old)
        r.status = "approved" if body.decision == "approve" else "rejected"
        r.decided_by, r.decided_at, r.note = admin.username, now, body.note.strip()[:300]
        session.add(r)
        n += 1
        await audit(session, admin.username, f"claude_import.skill.{r.status}", r.name)
    await session.commit()
    await ci.refresh_skills(session)
    return {"decided": n}


@router.get("/facts")
async def list_facts(status: ProposalStatus = ProposalStatus.pending, _: Principal = Depends(require_engineer),
                     session: AsyncSession = Depends(get_session)):
    rows = (await session.exec(select(MemoryProposal).where(MemoryProposal.status == status)
                               .order_by(MemoryProposal.id))).all()  # type: ignore[arg-type]
    rows = [r for r in rows if f"source:{ci.SOURCE}" in (r.tags or [])]
    return {"facts": [{"id": r.id, "content": r.content, "tags": r.tags, "submitted_by": r.submitted_by,
                       "created_at": r.created_at.isoformat() if r.created_at else None,
                       "reviewed_by": r.reviewed_by} for r in rows]}


@router.post("/facts/decide")
async def decide_facts(body: DecideIn, admin: Principal = Depends(require_admin),
                       session: AsyncSession = Depends(get_session)):
    """Approve or turn down imported facts in bulk: the same review as the Memory review, one item at a time."""
    from app.api.routes import ReviewIn, review_proposal

    if body.decision not in ("approve", "reject"):
        raise HTTPException(422, "decision: approve | reject")
    n = 0
    for pid in body.ids:
        p = await session.get(MemoryProposal, pid)
        if p is None or p.status != ProposalStatus.pending or f"source:{ci.SOURCE}" not in (p.tags or []):
            continue
        await review_proposal(pid, body.decision, ReviewIn(note=body.note), admin, session)
        n += 1
    return {"decided": n}
