"""Scheduler process: python -m app.worker"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.config import get_settings
from app.db import init_db, session_scope
from app.events import get_bus
from app.jobs import JOBS, run_job
from app.models import WatcherJob

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("mamba.worker")
COMMANDS = "mamba:commands"


def build_scheduler() -> tuple[AsyncIOScheduler, dict[str, str]]:
    s = get_settings()
    sched = AsyncIOScheduler(timezone=s.tz)
    poll = IntervalTrigger(seconds=s.critical_poll_seconds)
    triggers = {
        "aci_critical": (poll, f"every {s.critical_poll_seconds // 60} min"),
        "avi_critical": (poll, f"every {s.critical_poll_seconds // 60} min"),
        "grafana_critical": (poll, f"every {s.critical_poll_seconds // 60} min (+ webhook)"),
        "smb_index": (IntervalTrigger(minutes=s.smb_index_minutes), f"every {s.smb_index_minutes} min"),
        "nightly_audit": (CronTrigger.from_crontab(s.nightly_audit_cron, timezone=s.tz),
                          f"cron '{s.nightly_audit_cron}' {s.tz}"),
        "proactive_insights": (IntervalTrigger(minutes=s.insights_minutes), f"every {s.insights_minutes} min"),
    }
    if s.digest_times.strip():
        from apscheduler.triggers.combining import OrTrigger

        from app.engine.digest import digest_times

        times = digest_times()
        trig = OrTrigger([CronTrigger(hour=t.hour, minute=t.minute, timezone=s.tz) for t in times])
        triggers["environment_digest"] = (trig, "at " + ", ".join(t.strftime("%H:%M") for t in times) + f" {s.tz}")
    labels = {}
    for job_id, (trig, label) in triggers.items():
        sched.add_job(run_job, trig, args=[job_id], id=job_id, max_instances=1, coalesce=True,
                      misfire_grace_time=300)
        labels[job_id] = label
    return sched, labels


async def _sync_rows(sched: AsyncIOScheduler, labels: dict[str, str]) -> None:
    async with session_scope() as s:
        for job_id, (_, desc) in JOBS.items():
            row = await s.get(WatcherJob, job_id) or WatcherJob(id=job_id)
            row.description, row.trigger = desc, labels.get(job_id, "")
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
        item = await r.blpop(COMMANDS, timeout=5)
        if not item:
            continue
        try:
            cmd = json.loads(item[1])
            if cmd.get("run") in JOBS:
                asyncio.create_task(run_job(cmd["run"], force=True))
        except Exception:
            log.exception("bad command %r", item)


async def _warm_kb_and_audit() -> None:
    from sqlmodel import select

    from app.models import AuditRun

    await run_job("smb_index")
    async with session_scope() as s:
        has_run = (await s.exec(select(AuditRun).where(AuditRun.status == "ok"))).first()
    if not has_run:  # first boot: don't leave the Suggestions panel empty until 02:00
        await run_job("nightly_audit")


async def main() -> None:
    await init_db()
    sched, labels = build_scheduler()
    sched.start()
    log.info("scheduler started: %s", labels)
    # warm start: index docs and poll once so the UI has data immediately
    for job_id in ("aci_critical", "avi_critical", "grafana_critical"):
        asyncio.create_task(run_job(job_id))
    asyncio.create_task(_warm_kb_and_audit())
    asyncio.create_task(_command_loop())
    while True:
        await _sync_rows(sched, labels)
        await asyncio.sleep(30)


if __name__ == "__main__":
    asyncio.run(main())
