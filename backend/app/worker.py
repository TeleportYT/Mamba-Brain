"""Scheduler process: python -m app.worker"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.config import get_settings
from app.db import init_db, session_scope
from app.engine import schedules
from app.events import get_bus
from app.jobs import JOBS, run_job
from app.models import WatcherJob

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("mamba.worker")
COMMANDS = "mamba:commands"
HEARTBEAT_S = 30
_tasks: set[asyncio.Task] = set()  # asyncio keeps only weak references: hold running jobs here


def spawn(coro) -> asyncio.Task:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return t


def _every(seconds: int) -> str:
    return f"every {seconds // 60} min" if seconds % 60 == 0 else f"every {seconds} s"


LABELS: dict[str, str] = {}
APPLIED = schedules.Applied(sigs={}, defaults={})
SCHED: list[AsyncIOScheduler] = []  # the running scheduler, for commands that change schedules


def build_scheduler() -> tuple[AsyncIOScheduler, dict[str, str]]:
    s = get_settings()
    sched = AsyncIOScheduler(timezone=s.tz)
    poll = IntervalTrigger(seconds=s.critical_poll_seconds)
    every = _every(s.critical_poll_seconds)
    triggers = {
        "aci_critical": (poll, every),
        "avi_critical": (poll, every),
        "grafana_critical": (poll, every + " (+ webhook)"),
        "incidents": (IntervalTrigger(seconds=s.correlation_refresh_s or s.critical_poll_seconds),
                      _every(s.correlation_refresh_s or s.critical_poll_seconds) + " (+ when alerts change)"),
        "smb_index": (IntervalTrigger(minutes=s.smb_index_minutes), f"every {s.smb_index_minutes} min"),
        "nightly_audit": (CronTrigger.from_crontab(s.nightly_audit_cron, timezone=s.tz),
                          f"cron '{s.nightly_audit_cron}' {s.tz}"),
        "proactive_insights": (IntervalTrigger(minutes=s.insights_minutes), f"every {s.insights_minutes} min"),
        "network_map": (IntervalTrigger(minutes=s.network_map_minutes), f"every {s.network_map_minutes} min"),
    }
    if s.digest_times.strip():
        from apscheduler.triggers.combining import OrTrigger

        from app.engine.digest import digest_times

        times = digest_times()
        trig = OrTrigger([CronTrigger(hour=t.hour, minute=t.minute, timezone=s.tz) for t in times])
        triggers["environment_digest"] = (trig, "at " + ", ".join(t.strftime("%H:%M") for t in times) + f" {s.tz}")
    labels = {}
    for job_id, (trig, label) in triggers.items():
        sched.add_job(run_job, trig, args=[job_id], kwargs={"trigger": "schedule"}, id=job_id, max_instances=1,
                      coalesce=True, misfire_grace_time=300)
        labels[job_id] = label
    # team schedules (UI) may later replace these defaults; remember them so pausing an override restores them
    APPLIED.sigs.clear()
    APPLIED.defaults.clear()
    for job_id in JOBS:
        APPLIED.defaults[job_id] = triggers.get(job_id, (None, ""))
        APPLIED.sigs[job_id] = ("default",)
    return sched, labels


async def sync_schedules(sched: AsyncIOScheduler) -> dict[str, int]:
    """Apply the team's schedules from the database (no restart needed)."""
    res = schedules.reconcile(sched, await schedules.load(), APPLIED, LABELS)
    if any(res.values()):
        log.info("team schedules applied: %s", res)
    return res


async def _sync_rows(sched: AsyncIOScheduler, labels: dict[str, str]) -> None:
    async with session_scope() as s:
        for job_id, (_, desc) in JOBS.items():
            row = await s.get(WatcherJob, job_id) or WatcherJob(id=job_id)
            row.description = desc
            row.trigger = labels.get(job_id) or ("off: set MAMBA_DIGEST_TIMES" if job_id == "environment_digest"
                                                 else "not scheduled")
            j = sched.get_job(job_id)
            row.next_run = j.next_run_time.astimezone(UTC) if j and j.next_run_time else None
            s.add(row)
        await s.commit()


async def _command_loop() -> None:
    """'Run now' requests from the API arrive on a Redis list."""
    bus = get_bus()
    r = await bus._r()
    if r is None:
        return
    while True:
        try:
            # block shorter than the client's socket timeout; a timeout or a Redis blip must not end the loop
            item = await r.blpop(COMMANDS, timeout=2)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if "Timeout" not in type(exc).__name__:
                log.warning("run-now queue unavailable (%s); retrying", exc)
                await asyncio.sleep(2)
            continue
        if not item:
            continue
        try:
            cmd = json.loads(item[1])
            if cmd.get("run") in JOBS:
                log.info("run now: %s", cmd["run"])
                spawn(run_job(cmd["run"], force=True, trigger="run_now", by=str(cmd.get("by", ""))))
            elif cmd.get("run_schedule"):
                log.info("run now: schedule %s", cmd["run_schedule"])
                spawn(schedules.run_check(int(cmd["run_schedule"]), force=True, trigger="run_now",
                                          by=str(cmd.get("by", ""))))
            elif cmd.get("reload_schedules") and SCHED:
                spawn(sync_schedules(SCHED[0]))
        except Exception:
            log.exception("bad command %r", item)


async def _warm_alerts() -> None:
    """Poll once so the UI has data immediately, then correlate what the polls found."""
    await asyncio.gather(*(run_job(j, trigger="startup") for j in ("aci_critical", "avi_critical", "grafana_critical")))
    await run_job("incidents", trigger="startup")


async def _warm_kb_and_audit() -> None:
    from sqlmodel import select

    from app.engine import gaps, history
    from app.models import AuditRun

    if get_settings().demo_mode or get_settings().seed_demo_history:
        async with session_scope() as s:
            await history.seed_demo(s)
            await gaps.seed_demo(s)

    await run_job("smb_index", trigger="startup")
    await run_job("network_map", trigger="startup")
    async with session_scope() as s:
        has_run = (await s.exec(select(AuditRun).where(AuditRun.status == "ok"))).first()
    if not has_run:  # first boot: don't leave the Suggestions panel empty until 02:00
        await run_job("nightly_audit", trigger="startup")


async def main() -> None:
    await init_db()
    from app import sites

    try:
        await sites.refresh()  # the backend seeds the table; the worker only reads it
    except Exception as exc:
        log.warning("sites not loaded yet (%s); using .env until the next refresh", exc)
    spawn(sites._refresher(sites.REFRESH_S))
    from app.jobs import mark_interrupted

    if n := await mark_interrupted():
        log.info("%d run(s) interrupted by the last stop marked as such", n)
    sched, labels = build_scheduler()
    LABELS.update(labels)
    SCHED[:] = [sched]
    sched.start()
    log.info("scheduler started: %s", labels)
    # warm start: index docs and poll once so the UI has data immediately
    spawn(_warm_alerts())
    spawn(_warm_kb_and_audit())
    spawn(_command_loop())
    while True:
        await heartbeat(sched)
        await asyncio.sleep(HEARTBEAT_S)


async def heartbeat(sched: AsyncIOScheduler) -> None:
    """Publish 'the worker is alive' (the UI shows it; Run now falls back to the API when it is missing)
    and refresh next-run times. A failure here must never stop the scheduler."""
    try:
        from app.ingestion.embedder import embedder_status

        # the worker indexes: its search model is the one that decides what the index holds (health page)
        await get_bus().set_state("worker", {"at": datetime.now(UTC).isoformat(), "jobs": len(sched.get_jobs()),
                                             "running": sched.running, "embedder": embedder_status()},
                                  ttl_s=HEARTBEAT_S * 3)
        await sync_schedules(sched)
        await _sync_rows(sched, LABELS)
    except Exception:
        log.exception("heartbeat failed")


if __name__ == "__main__":
    asyncio.run(main())
