"""TAC reports: sanitized copies of reports for vendor support, reviewed by a person before they leave the site.

Flow: an engineer makes a report (from pasted text, one of The Watcher's answers, an alert, a past incident or the
environment state) -> it is sanitized and leak-checked at once -> the engineer reviews the side-by-side preview,
masks or keeps words, edits by hand if needed -> approves (only with a clean leak check; with
MAMBA_TAC_FOUR_EYES someone else must approve) -> downloads the sanitized copy. Export checks again.
TAC's reply can be pasted back to read it with the real names (`reveal`). Every step is audited.

The original and the mapping are shown on-prem to signed-in users only; they are never part of an export.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth.ad_ldap import Principal, current_user, require_admin, require_engineer
from app.config import get_settings
from app.db import get_session
from app.engine import sanitize as S
from app.engine import tac_report as tr
from app.events import audit
from app.models import SanitizeTerm, TacReport

router = APIRouter(prefix="/api/tac-reports", tags=["tac-reports"])


class ReportIn(BaseModel):
    source: Literal["paste", "chat", "alert", "incident", "environment"] = "paste"
    ref: str = Field("", max_length=40)
    text: str = Field("", max_length=tr.MAX_TEXT)
    title: str = Field("", max_length=200)
    style: Literal["as_is", "tac_case"] = "as_is"
    vendor: Literal["cisco", "vmware", "other", ""] = ""
    case_number: str = Field("", max_length=60)


class ReportPatch(BaseModel):
    sanitized: str | None = Field(None, max_length=tr.MAX_TEXT * 2)
    title: str | None = Field(None, max_length=200)
    case_number: str | None = Field(None, max_length=60)
    vendor: Literal["cisco", "vmware", "other", ""] | None = None
    note: str | None = Field(None, max_length=500)


class WordIn(BaseModel):
    text: str = Field(min_length=2, max_length=200)
    action: Literal["mask", "keep"] = "mask"
    kind: str = Field("name", max_length=20)
    scope: Literal["report", "always"] = "report"


class RevealIn(BaseModel):
    text: str = Field(min_length=1, max_length=tr.MAX_TEXT)


class TermIn(BaseModel):
    text: str = Field(min_length=2, max_length=200)
    action: Literal["mask", "keep"] = "mask"
    kind: str = Field("name", max_length=20)


def _out(row: TacReport, full: bool = True) -> dict:
    d = row.model_dump()
    d["leak_count"] = len(row.leaks or [])
    d["masked"] = sum(1 for e in row.mapping or [] if e.get("count"))
    d["mapping"] = [{k: e.get(k) for k in ("kind", "real", "token", "count")}
                    for e in row.mapping or [] if e.get("count")]
    d.pop("nets", None)
    if not full:
        for k in ("original", "sanitized", "mapping", "leaks", "extra_mask", "extra_keep"):
            d.pop(k, None)
    return d


async def _get(session: AsyncSession, report_id: int) -> TacReport:
    row = await session.get(TacReport, report_id)
    if row is None:
        raise HTTPException(404, "report not found")
    return row


async def _save(session: AsyncSession, row: TacReport) -> TacReport:
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


@router.get("")
async def list_reports(limit: int = 50, _: Principal = Depends(current_user),
                       session: AsyncSession = Depends(get_session)):
    rows = (await session.exec(select(TacReport).order_by(TacReport.id.desc())  # type: ignore[union-attr]
                               .limit(max(1, min(limit, 200))))).all()
    return {"reports": [_out(r, full=False) for r in rows], "four_eyes": get_settings().tac_four_eyes}


@router.post("")
async def create(body: ReportIn, user: Principal = Depends(require_engineer),
                 session: AsyncSession = Depends(get_session)):
    if body.source not in ("paste", "environment") and not body.ref.strip().isdigit():
        raise HTTPException(422, f"say which {body.source} (its number)")
    try:
        title, material = await tr.build(session, body.source, body.ref.strip(), body.text)
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0] if exc.args else "not found")) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    title = body.title.strip() or title
    how = ""
    if body.style == "tac_case":
        material, how = await tr.write_case(title, material, body.vendor)
    row = TacReport(title=title, source=body.source, source_ref=body.ref.strip(), style=body.style,
                    vendor=body.vendor, case_number=body.case_number.strip(), original=material[:tr.MAX_TEXT * 2],
                    created_by=user.username, note=f"written up by {how}" if how else "")
    await tr.resanitize(session, row)
    row = await _save(session, row)
    await audit(session, user.username, "tac_report.create", str(row.id), source=row.source, ref=row.source_ref,
                style=row.style, masked=_out(row)["masked"], leaks=len(row.leaks))
    return _out(row)


@router.get("/rules")
async def rules(_: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    """What is masked and where the names come from (counts only for the glossary, denylist and sites)."""
    r = await tr.rules_for(session)
    terms = (await session.exec(select(SanitizeTerm).order_by(SanitizeTerm.id))).all()  # type: ignore[arg-type]
    return {"mask": r.mask, "ip_mode": r.ip_mode, "file": r.file, "error": r.error, "sources": r.sources,
            "internal_domains": r.internal_domains, "keep_domains": sorted(r.keep_domains),
            "terms": [t.model_dump() for t in terms], "kinds": S.KINDS,
            "four_eyes": get_settings().tac_four_eyes}


@router.post("/rules/terms")
async def add_term(body: TermIn, user: Principal = Depends(require_engineer),
                   session: AsyncSession = Depends(get_session)):
    if body.action == "keep" and not user.is_admin:
        raise HTTPException(403, "only an admin can mark a word as always kept")
    t = await _save(session, SanitizeTerm(text=body.text.strip(), kind=body.kind if body.kind in S.KINDS else "name",
                                          action=body.action, created_by=user.username))
    await audit(session, user.username, f"tac_term.{body.action}", str(t.id), kind=t.kind)
    return t.model_dump()


@router.post("/rules/terms/{term_id}/remove")
async def remove_term(term_id: int, user: Principal = Depends(require_admin),
                      session: AsyncSession = Depends(get_session)):
    t = await session.get(SanitizeTerm, term_id)
    if t is None:
        raise HTTPException(404, "not found")
    await session.delete(t)
    await session.commit()
    await audit(session, user.username, "tac_term.remove", str(term_id))
    return {"ok": True}


@router.get("/{report_id}")
async def get_report(report_id: int, _: Principal = Depends(current_user),
                     session: AsyncSession = Depends(get_session)):
    return _out(await _get(session, report_id))


@router.patch("/{report_id}")
async def update(report_id: int, body: ReportPatch, user: Principal = Depends(require_engineer),
                 session: AsyncSession = Depends(get_session)):
    row = await _get(session, report_id)
    if body.title is not None and body.title.strip():
        row.title = body.title.strip()
    if body.case_number is not None:
        row.case_number = body.case_number.strip()
    if body.vendor is not None:
        row.vendor = body.vendor
    if body.note is not None:
        row.note = body.note.strip()
    if body.title is not None:
        await tr.resanitize_title(session, row)
    if body.sanitized is not None and body.sanitized != row.sanitized:
        row.sanitized, row.edited = body.sanitized, True
    await tr.recheck(session, row)
    row.status, row.approved_by, row.approved_at = "draft", "", None  # any change needs a new approval
    row.updated_at = datetime.now(UTC)
    row = await _save(session, row)
    await audit(session, user.username, "tac_report.edit", str(row.id), edited=row.edited, leaks=len(row.leaks))
    return _out(row)


@router.post("/{report_id}/word")
async def word(report_id: int, body: WordIn, user: Principal = Depends(require_engineer),
               session: AsyncSession = Depends(get_session)):
    """Mask a word the rules missed, or keep one they masked, then sanitize again from the original."""
    row = await _get(session, report_id)
    text = body.text.strip()
    kind = body.kind if body.kind in S.KINDS else "name"
    if body.scope == "always":
        if body.action == "keep" and not user.is_admin:
            raise HTTPException(403, "only an admin can mark a word as always kept; keep it in this report instead")
        session.add(SanitizeTerm(text=text, kind=kind, action=body.action, created_by=user.username))
    elif body.action == "mask":
        row.extra_mask = [*[e for e in row.extra_mask or [] if e.get("text", "").lower() != text.lower()],
                          {"text": text, "kind": kind}]
        row.extra_keep = [k for k in row.extra_keep or [] if k.lower() != text.lower()]
    else:
        row.extra_keep = [*[k for k in row.extra_keep or [] if k.lower() != text.lower()], text]
        row.extra_mask = [e for e in row.extra_mask or [] if e.get("text", "").lower() != text.lower()]
    await session.commit()
    await tr.resanitize(session, row)
    row = await _save(session, row)
    await audit(session, user.username, f"tac_report.{body.action}", str(row.id), scope=body.scope, kind=kind)
    return _out(row)


@router.post("/{report_id}/resanitize")
async def resanitize(report_id: int, user: Principal = Depends(require_engineer),
                     session: AsyncSession = Depends(get_session)):
    """Sanitize the original again with today's rules (discards hand edits)."""
    row = await _get(session, report_id)
    await tr.resanitize(session, row)
    row = await _save(session, row)
    await audit(session, user.username, "tac_report.resanitize", str(row.id), leaks=len(row.leaks))
    return _out(row)


@router.post("/{report_id}/approve")
async def approve(report_id: int, user: Principal = Depends(require_engineer),
                  session: AsyncSession = Depends(get_session)):
    row = await _get(session, report_id)
    if get_settings().tac_four_eyes and row.created_by == user.username:
        raise HTTPException(403, "four-eyes is on: someone other than the report's author must approve it")
    if await tr.recheck(session, row):
        await _save(session, row)
        raise HTTPException(409, f"the leak check found {len(row.leaks)} item(s): mask or edit them first")
    row.status, row.approved_by, row.approved_at = "approved", user.username, datetime.now(UTC)
    row = await _save(session, row)
    await audit(session, user.username, "tac_report.approve", str(row.id))
    return _out(row)


@router.get("/{report_id}/export")
async def export(report_id: int, fmt: Literal["md", "txt"] = "md", user: Principal = Depends(require_engineer),
                 session: AsyncSession = Depends(get_session)):
    row = await _get(session, report_id)
    if row.status not in ("approved", "exported"):
        raise HTTPException(409, "approve the sanitized report first")
    if await tr.recheck(session, row):  # the rules may have grown since approval
        row.status, row.approved_by, row.approved_at = "draft", "", None
        await _save(session, row)
        raise HTTPException(409, "the leak check now finds something: review the report again")
    body = tr.export_text(row, fmt)
    row.status, row.exported_by, row.exported_at = "exported", user.username, datetime.now(UTC)
    row.exports += 1
    await _save(session, row)
    await audit(session, user.username, "tac_report.export", str(row.id), fmt=fmt, case=row.case_number,
                bytes=len(body.encode()))
    case = "".join(c for c in row.case_number if c.isalnum())
    name = f"tac-report-{row.id}{'-' + case if case else ''}.{fmt}"
    return PlainTextResponse(body, media_type="text/markdown" if fmt == "md" else "text/plain",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/{report_id}/reveal")
async def reveal(report_id: int, body: RevealIn, user: Principal = Depends(current_user),
                 session: AsyncSession = Depends(get_session)):
    """TAC's reply with the real names back in (read on-prem; not stored)."""
    row = await _get(session, report_id)
    text, n = S.reveal(body.text, tr.mapping_of(row))
    await audit(session, user.username, "tac_report.reveal", str(row.id), replaced=n)
    return {"text": text, "replaced": n}
