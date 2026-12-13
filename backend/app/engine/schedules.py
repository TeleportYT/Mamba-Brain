"""Team-managed schedules: created, edited, paused and deleted from the UI at runtime.

Rows live in the `schedule` table. The worker reconciles them into APScheduler on every heartbeat and at
once when the API asks (a `reload_schedules` command), so a change needs no restart and no new import.

* kind "check": The Watcher answers the team's question read-only on the schedule. The result is kept
  (last N runs), published to the live feed, and optionally emailed through the on-prem relay.
* kind "job": a new schedule for a built-in job (pollers, indexer, audit, insights, digest). Deleting
  or pausing the row brings the default schedule back.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

from apscheduler.triggers.base import BaseTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.db import session_scope
from app.events import get_bus
from app.models import JobRun, Schedule, ScheduleRun

log = logging.getLogger("mamba.schedules")
PREFIX = "sched:"
EMAIL = re.compile(r"^[^@\s,]+@[^@\s,]+$")
HEARTBEAT = re.compile(r"^(Still |Model is reasoning|First words after)")
ATTENTION = re.compile(r"^\s*\**\s*status\s*:?\s*\**\s*:?\s*attention", re.I | re.M)
CHECK_RULES = (
    "This is a scheduled check the team set up; nobody is waiting in the chat. Check it now with your read-only "
    "tools. Start your answer with exactly one line: 'STATUS: OK' if nothing needs the team, or "
    "'STATUS: ATTENTION' if something does. Then the findings, briefly, with citations."
)


class ScheduleError(ValueError):
    pass


def trigger_for(every_minutes: int | None, cron: str) -> BaseTrigger:
    tz = get_settings().tz
    if cron.strip():
        try:
            return CronTrigger.from_crontab(cron.strip(), timezone=tz)
        except ValueError as exc:
            raise ScheduleError(f"bad cron '{cron}': {exc}") from exc
    if every_minutes:
        return IntervalTrigger(minutes=every_minutes, timezone=tz)
    raise ScheduleError("set every_minutes or cron")


def next_runs(trig: BaseTrigger, n: int = 3, now: datetime | None = None) -> list[datetime]:
    out: list[datetime] = []
    prev, t = None, now or datetime.now(UTC)
    for _ in range(n):
        nxt = trig.get_next_fire_time(prev, t)
        if nxt is None:
            break
        out.append(nxt)
        prev, t = nxt, nxt + timedelta(seconds=1)
    return out


def label(row: Schedule) -> str:
    if row.cron.strip():
        return f"cron '{row.cron.strip()}' {get_settings().tz}"
    m = row.every_minutes or 0
    return f"every {m // 60} h" if m % 60 == 0 and m >= 60 else f"every {m} min"


def validate(row: Schedule, *, existing: int = 0) -> list[datetime]:
    """Raise ScheduleError on anything the worker could not run safely; return the next run times."""
    from app.jobs import JOBS

    s = get_settings()
    row.name = row.name.strip()[:120]
    if not row.name:
        raise ScheduleError("name is required")
    if row.kind not in ("check", "job"):
        raise ScheduleError("kind must be check or job")
    if row.kind == "job" and row.job_id not in JOBS:
        raise ScheduleError(f"unknown job '{row.job_id}' (one of: {', '.join(JOBS)})")
    if row.kind == "check":
        row.prompt = row.prompt.strip()
        if len(row.prompt) < 5 or len(row.prompt) > 2000:
            raise ScheduleError("the check needs a question of 5 to 2000 characters")
    if row.every_minutes is not None and row.every_minutes <= 0:
        raise ScheduleError("every_minutes must be positive")
    if row.notify not in ("none", "always", "attention"):
        raise ScheduleError("notify must be none, always or attention")
    to = [x.strip() for x in row.notify_to.split(",") if x.strip()]
    if any(not EMAIL.match(x) for x in to):
        raise ScheduleError("notify_to must be comma-separated email addresses")
    if row.notify != "none" and not to:
        raise ScheduleError("notify needs at least one address in notify_to")
    row.notify_to = ", ".join(to)
    if existing >= s.schedule_max:
        raise ScheduleError(f"at most {s.schedule_max} schedules")
    runs = next_runs(trigger_for(row.every_minutes, row.cron), 4)
    if not runs:
        raise ScheduleError("this schedule never fires")
    floor = s.schedule_min_minutes if row.kind == "check" else s.schedule_job_min_minutes
    gap = min(((b - a).total_seconds() for a, b in zip(runs, runs[1:], strict=False)), default=10**9)
    if gap < floor * 60 - 1:
        raise ScheduleError(f"runs every {gap / 60:g} min: {row.kind}s may run at most every {floor} min "
                            f"(MAMBA_SCHEDULE_{'' if row.kind == 'check' else 'JOB_'}MIN_MINUTES)")
    return runs[:3]


# ------------------------------------------------------------------ run --- #
def needs_attention(answer: str) -> bool:
    return bool(ATTENTION.search(answer[:400]))


async def run_check(schedule_id: int, *, force: bool = False, trigger: str = "team", by: str = "") -> str:
    """Ask The Watcher the scheduled question, keep the result, and notify if asked to."""
    from app import metrics
    from app.engine.reasoning import Reasoner, close_clients

    s = get_settings()
    async with session_scope() as session:
        row = await session.get(Schedule, schedule_id)
        if row is None or row.kind != "check" or (not row.enabled and not force):
            return "skipped"
        prompt, name = row.prompt, row.name
    await get_bus().publish("schedule.started", {"id": schedule_id, "name": name})
    t0, started = time.perf_counter(), time.monotonic()
    out: list[str] = []
    steps: list[dict] = []
    error = ""
    async with session_scope() as session:
        jr = JobRun(job_id=f"check:{schedule_id}", schedule_id=schedule_id, trigger=trigger,
                    triggered_by=(by or name)[:120])
        session.add(jr)
        await session.commit()
        await session.refresh(jr)
        run_id = jr.id
    async with session_scope() as session:
        r = Reasoner(session)
        try:
            async for ev in r.run(f"{prompt}\n\n{CHECK_RULES}"):
                if ev["type"] == "token":
                    out.append(ev["text"])
                elif ev["type"] == "trace" and not HEARTBEAT.match(str(ev.get("detail", ""))) and len(steps) < 60:
                    steps.append({"name": str(ev.get("step", "")), "detail": str(ev.get("detail", ""))[:300],
                                  "count": None, "ok": True, "ms": None})
                elif ev["type"] == "error":
                    error = str(ev.get("message", "error"))
        except Exception as exc:  # a broken check must never stop the worker
            log.exception("schedule %s failed", schedule_id)
            error = f"{type(exc).__name__}: {exc}"
        finally:
            await close_clients(r)
        await metrics.record(session, r, source="schedule", username=f"schedule:{schedule_id}", started=started,
                             error=error)
    answer = "".join(out).strip()
    attention = bool(error) or needs_attention(answer)
    status = f"error: {error}"[:300] if error else ("attention" if attention else "ok")
    ms = int((time.perf_counter() - t0) * 1000)
    async with session_scope() as session:
        row = await session.get(Schedule, schedule_id)
        if row is None:  # deleted while running
            return status
        row.last_run, row.last_status, row.last_attention = datetime.now(UTC), status, attention
        row.last_result = answer or error
        session.add(row)
        session.add(ScheduleRun(schedule_id=schedule_id, status=status, attention=attention,
                                result=answer or error, duration_ms=ms))
        jr = await session.get(JobRun, run_id)
        if jr is not None:
            jr.finished_at, jr.duration_ms = datetime.now(UTC), ms
            jr.status = "error" if error else ("attention" if attention else "ok")
            jr.summary, jr.error, jr.steps = answer, error[:2000], steps
            jr.stats = {"question": prompt[:2000]}
            session.add(jr)
        await session.commit()
        from app.jobs import prune_runs

        await prune_runs(session, f"check:{schedule_id}", s.job_keep_runs)
        await _prune(session, schedule_id, s.schedule_keep_runs)
        notify, to = row.notify, [x.strip() for x in row.notify_to.split(",") if x.strip()]
    await get_bus().publish("schedule.finished", {"id": schedule_id, "name": name, "status": status,
                                                  "attention": attention, "ms": ms})
    if to and (notify == "always" or (notify == "attention" and attention)):
        try:
            await send_result(name, status, answer or error, to)
        except Exception as exc:
            log.warning("schedule %s: email failed: %s", schedule_id, exc)
            status += f" (email failed: {exc})"
    return status


async def _prune(session: AsyncSession, schedule_id: int, keep: int) -> None:
    rows = (await session.exec(select(ScheduleRun).where(ScheduleRun.schedule_id == schedule_id)
                               .order_by(ScheduleRun.id.desc()))).all()  # type: ignore[union-attr]
    for old in rows[keep:]:
        await session.delete(old)
    await session.commit()


async def send_result(name: str, status: str, body: str, to: list[str]) -> None:
    from app.engine import digest

    s = get_settings()
    if not s.smtp_host or not s.digest_from:
        raise RuntimeError("set MAMBA_SMTP_HOST and MAMBA_DIGEST_FROM to email scheduled checks")
    msg = EmailMessage()
    msg["Subject"] = f"[The Watcher] {name}: {status.upper() if status == 'attention' else status}"
    msg["From"], msg["To"] = s.digest_from, ", ".join(to)
    msg.set_content(f"{body}\n\n-- The Watcher (read-only), scheduled check '{name}'")
    await asyncio.to_thread(digest._send_sync, msg)


# ------------------------------------------------------------- worker --- #
@dataclass
class Applied:
    """What the worker has put into APScheduler, so a reconcile only touches what changed."""

    sigs: dict[str, tuple]
    defaults: dict[str, tuple[BaseTrigger | None, str]]  # built-in job id -> its config trigger (None: off) and label


async def load() -> list[Schedule]:
    async with session_scope() as session:
        return list((await session.exec(select(Schedule))).all())


def reconcile(sched: Any, rows: list[Schedule], applied: Applied, labels: dict[str, str]) -> dict[str, int]:
    """Bring APScheduler in line with the table. Pure apart from the scheduler, so it is easy to test."""
    from app.jobs import run_job

    want: dict[str, Schedule] = {}
    overrides: dict[str, Schedule] = {}
    for r in rows:
        if not r.enabled:
            continue
        if r.kind == "check":
            want[f"{PREFIX}{r.id}"] = r
        elif r.kind == "job":
            prev = overrides.get(r.job_id)
            if prev is None or (r.updated_at or r.created_at) > (prev.updated_at or prev.created_at):
                overrides[r.job_id] = r
    added = changed = removed = 0
    for job_id, r in want.items():
        sig = (r.every_minutes, r.cron, r.updated_at)
        if applied.sigs.get(job_id) == sig:
            continue
        try:
            trig = trigger_for(r.every_minutes, r.cron)
        except ScheduleError as exc:
            log.warning("schedule %s skipped: %s", r.id, exc)
            continue
        if sched.get_job(job_id):
            sched.reschedule_job(job_id, trigger=trig)
            changed += 1
        else:
            sched.add_job(run_check, trig, args=[r.id], kwargs={"trigger": "team", "by": r.name}, id=job_id,
                          max_instances=1, coalesce=True, misfire_grace_time=600)
            added += 1
        applied.sigs[job_id] = sig
    for job_id in [j.id for j in sched.get_jobs() if j.id.startswith(PREFIX) and j.id not in want]:
        sched.remove_job(job_id)
        applied.sigs.pop(job_id, None)
        removed += 1
    for job_id, (default_trig, default_label) in applied.defaults.items():
        r = overrides.get(job_id)
        sig = ("override", r.id, r.every_minutes, r.cron, r.updated_at) if r else ("default",)
        if applied.sigs.get(job_id) == sig:
            continue
        trig = default_trig
        if r:
            try:
                trig = trigger_for(r.every_minutes, r.cron)
            except ScheduleError as exc:
                log.warning("schedule %s skipped: %s", r.id, exc)
                continue
        if trig is None:  # no default schedule (digest without MAMBA_DIGEST_TIMES) and no team override
            if sched.get_job(job_id):
                sched.remove_job(job_id)
            labels.pop(job_id, None)
        elif sched.get_job(job_id):
            sched.reschedule_job(job_id, trigger=trig)
        else:
            sched.add_job(run_job, trig, args=[job_id], id=job_id, max_instances=1, coalesce=True,
                          misfire_grace_time=300)
        if trig is not None and hasattr(sched, "modify_job"):  # say in each run's record which schedule fired it
            sched.modify_job(job_id, kwargs={"trigger": "team", "by": r.name, "schedule_id": r.id} if r
                             else {"trigger": "schedule"})
        if trig is not None:
            labels[job_id] = f"team: {label(r)} ({r.name})" if r else default_label
        applied.sigs[job_id] = sig
        changed += 1
    return {"added": added, "changed": changed, "removed": removed}
