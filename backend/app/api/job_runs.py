"""Run history of every job and team check: what ran, why, for how long, the steps and what it found.

Read-only and visible to every signed-in user (the Jobs panel). Rows are written by app.jobs.run_job and
app.engine.schedules.run_check.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth.ad_ldap import Principal, current_user
from app.db import get_session
from app.engine.runlog import TRIGGERS
from app.models import Alert, JobRun, PastIncident, Schedule, Suggestion

router = APIRouter(prefix="/api/job-runs", tags=["jobs"])
LIGHT = ("id", "job_id", "schedule_id", "trigger", "triggered_by", "started_at", "finished_at", "duration_ms",
         "status", "summary", "error", "finding_count")


def _light(r: JobRun) -> dict:
    d = {k: getattr(r, k) for k in LIGHT}
    d["trigger_label"] = TRIGGERS.get(r.trigger, r.trigger)
    d["summary"] = (r.summary or "")[:600]
    d["steps"] = len(r.steps or [])
    sev: dict[str, int] = {}
    for f in r.findings or []:
        sev[f.get("severity", "")] = sev.get(f.get("severity", ""), 0) + 1
    d["by_severity"] = sev
    return d


@router.get("")
async def list_runs(job: str, limit: int = 30, _: Principal = Depends(current_user),
                    session: AsyncSession = Depends(get_session)):
    """Newest first. `job` is a built-in job id or check:<schedule id>."""
    rows = (await session.exec(select(JobRun).where(JobRun.job_id == job)
                               .order_by(JobRun.id.desc()).limit(max(1, min(limit, 200))))).all()  # type: ignore
    return {"job": job, "runs": [_light(r) for r in rows]}


@router.get("/{run_id}")
async def get_run(run_id: int, _: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    r = await session.get(JobRun, run_id)
    if r is None:
        raise HTTPException(404)
    d = r.model_dump()
    d["trigger_label"] = TRIGGERS.get(r.trigger, r.trigger)
    if r.schedule_id:
        sch = await session.get(Schedule, r.schedule_id)
        d["schedule_name"] = sch.name if sch else ""
    # say what each linked item is now: a suggestion may be dismissed since, an alert cleared
    links: dict[str, set[int]] = {}
    for f in d["findings"] or []:
        if (lk := f.get("link")) and lk.get("id") is not None:
            links.setdefault(lk["kind"], set()).add(int(lk["id"]))
    now: dict[tuple[str, int], str] = {}
    for kind, model, attr in (("suggestion", Suggestion, "status"), ("alert", Alert, "state"),
                              ("past_incident", PastIncident, "resolved_at")):
        ids = links.get(kind)
        if not ids:
            continue
        for row in (await session.exec(select(model).where(model.id.in_(ids)))).all():  # type: ignore[attr-defined]
            v = getattr(row, attr)
            now[(kind, row.id)] = "cleared" if kind == "past_incident" else str(v)
    for f in d["findings"] or []:
        lk = f.get("link")
        if lk and lk.get("id") is not None:
            lk["now"] = now.get((lk["kind"], int(lk["id"])), "gone")
    return d
