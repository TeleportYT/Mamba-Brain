"""Team-managed schedules: everyone can see them, Mamba-Admins create, edit, pause, run and delete them."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth.ad_ldap import Principal, current_user, require_admin
from app.db import get_session
from app.engine import schedules as eng
from app.events import audit, get_bus
from app.jobs import JOBS
from app.models import JobRun, Schedule, ScheduleRun

router = APIRouter(prefix="/api/schedules", tags=["schedules"])


class ScheduleIn(BaseModel):
    name: str
    kind: str = "check"
    job_id: str = ""
    prompt: str = ""
    every_minutes: int | None = Field(default=None, ge=1, le=60 * 24 * 31)
    cron: str = ""
    enabled: bool = True
    notify: str = "none"
    notify_to: str = ""


class SchedulePatch(BaseModel):
    name: str | None = None
    kind: str | None = None
    prompt: str | None = None
    job_id: str | None = None
    every_minutes: int | None = Field(default=None, ge=1, le=60 * 24 * 31)
    cron: str | None = None
    enabled: bool | None = None
    notify: str | None = None
    notify_to: str | None = None


def _out(row: Schedule) -> dict:
    d = row.model_dump()
    try:
        nxt = eng.next_runs(eng.trigger_for(row.every_minutes, row.cron), 1) if row.enabled else []
    except eng.ScheduleError:
        nxt = []
    d["schedule"] = eng.label(row)
    d["next_run"] = nxt[0].isoformat() if nxt else None
    return d


async def _tell_worker(payload: dict) -> bool:
    """Ask a live worker to act now. False when no worker is alive (the caller then falls back)."""
    from app.api.routes import _worker_state

    if (await _worker_state())["worker"] != "up":
        return False
    r = await get_bus()._r()
    await r.rpush("mamba:commands", json.dumps(payload))
    return True


@router.get("")
async def list_schedules(_: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    rows = (await session.exec(select(Schedule).order_by(Schedule.id))).all()  # type: ignore[arg-type]
    return {"schedules": [_out(r) for r in rows], "jobs": [{"id": k, "description": v[1]} for k, v in JOBS.items()]}


@router.post("/preview")
async def preview(body: ScheduleIn, _: Principal = Depends(current_user)):
    """Validate without saving and show the next run times, so the form can say 'next: Sun 07:00, …'."""
    try:
        runs = eng.validate(Schedule(**body.model_dump()))
    except eng.ScheduleError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"next_runs": [r.isoformat() for r in runs]}


@router.post("")
async def create(body: ScheduleIn, admin: Principal = Depends(require_admin),
                 session: AsyncSession = Depends(get_session)):
    row = Schedule(**body.model_dump(), created_by=admin.username)
    count = (await session.exec(select(func.count()).select_from(Schedule))).one()
    try:
        eng.validate(row, existing=int(count))
    except eng.ScheduleError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.add(row)
    await session.commit()
    await session.refresh(row)
    await audit(session, admin.username, "schedule.create", str(row.id), name=row.name, kind=row.kind,
                schedule=eng.label(row))
    await _tell_worker({"reload_schedules": True})
    return _out(row)


@router.patch("/{schedule_id}")
async def update(schedule_id: int, body: SchedulePatch, admin: Principal = Depends(require_admin),
                 session: AsyncSession = Depends(get_session)):
    row = await session.get(Schedule, schedule_id)
    if row is None:
        raise HTTPException(404)
    changes = body.model_dump(exclude_unset=True)
    if "cron" in changes and changes["cron"]:
        changes.setdefault("every_minutes", None)
    if changes.get("every_minutes"):
        changes.setdefault("cron", "")
    for k, v in changes.items():
        setattr(row, k, v)
    try:
        eng.validate(row)
    except eng.ScheduleError as exc:
        await session.rollback()
        raise HTTPException(422, str(exc)) from exc
    row.updated_at = datetime.now(UTC)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    await audit(session, admin.username, "schedule.update", str(row.id), changes=sorted(changes))
    await _tell_worker({"reload_schedules": True})
    return _out(row)


@router.delete("/{schedule_id}")
async def delete(schedule_id: int, admin: Principal = Depends(require_admin),
                 session: AsyncSession = Depends(get_session)):
    row = await session.get(Schedule, schedule_id)
    if row is None:
        raise HTTPException(404)
    for run in (await session.exec(select(ScheduleRun).where(ScheduleRun.schedule_id == schedule_id))).all():
        await session.delete(run)
    for jr in (await session.exec(select(JobRun).where(JobRun.job_id == f"check:{schedule_id}"))).all():
        await session.delete(jr)
    await session.delete(row)
    await session.commit()
    await audit(session, admin.username, "schedule.delete", str(schedule_id), name=row.name)
    await _tell_worker({"reload_schedules": True})
    return {"deleted": schedule_id}


@router.post("/{schedule_id}/run")
async def run_now(schedule_id: int, bg: BackgroundTasks, admin: Principal = Depends(require_admin),
                  session: AsyncSession = Depends(get_session)):
    from app.jobs import run_job

    row = await session.get(Schedule, schedule_id)
    if row is None:
        raise HTTPException(404)
    payload = {"run_schedule": row.id} if row.kind == "check" else {"run": row.job_id}
    where = "worker" if await _tell_worker({**payload, "by": admin.username}) else "api"
    if where == "api":
        if row.kind == "check":
            bg.add_task(eng.run_check, row.id, force=True, trigger="run_now", by=admin.username)
        else:
            bg.add_task(run_job, row.job_id, force=True, trigger="run_now", by=admin.username)
    await audit(session, admin.username, "schedule.run", str(row.id), where=where)
    return {"queued": row.id, "runs_in": where}


@router.get("/{schedule_id}/runs")
async def runs(schedule_id: int, _: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    rows = (await session.exec(select(ScheduleRun).where(ScheduleRun.schedule_id == schedule_id)
                               .order_by(ScheduleRun.id.desc()).limit(30))).all()  # type: ignore[union-attr]
    return rows
