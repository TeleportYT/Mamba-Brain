"""Background job bodies shared by the worker's scheduler and "Run now"."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from app.connectors.aci_apic import ApicFabric
from app.connectors.avi_lb import AviClient
from app.connectors.grafana import GrafanaClient
from app.db import session_scope
from app.engine import critical_triage as triage
from app.engine.nightly_audit import run_audit
from app.events import get_bus
from app.ingestion.smb_watcher import index_once
from app.models import AlertSource, WatcherJob


async def aci_critical() -> str:
    from app.engine import history

    apic = ApicFabric.from_settings()
    try:
        obs = await triage.collect_aci(apic)
        async with session_scope() as s:
            res = str(await triage.ingest(s, AlertSource.aci, obs))
            await history.enrich(s, apic)  # APIC changes just before each cleared incident (often the fix)
    finally:
        await apic.aclose()
    if apic.errors:
        res += " | unreachable sites: " + "; ".join(f"{k}: {v}" for k, v in apic.errors.items())
    return res


async def avi_critical() -> str:
    avi = AviClient.from_settings()
    try:
        obs = await triage.collect_avi(avi)
    finally:
        await avi.aclose()
    async with session_scope() as s:
        return str(await triage.ingest(s, AlertSource.avi, obs))


async def grafana_critical() -> str:
    g = GrafanaClient.from_settings()
    try:
        obs = await triage.collect_grafana(g)
    finally:
        await g.aclose()
    async with session_scope() as s:
        return str(await triage.ingest(s, AlertSource.grafana, obs))


async def smb_index() -> str:
    async with session_scope() as s:
        return str((await index_once(s)).__dict__)


async def nightly_audit() -> str:
    async with session_scope() as s:
        run = await run_audit(s)
        return f"run {run.id}: {run.status}, {run.findings} findings"


async def environment_digest() -> str:
    from app.engine import digest

    async with session_scope() as s:
        r = await digest.run(s)
    return f"sent to {len(r['to'])} recipient(s): {r['counts']} (summary by {r['summary_by']})"


async def proactive_insights() -> str:
    from app.engine import insights

    async with session_scope() as s:
        return str(await insights.run(s))


JOBS: dict[str, tuple[Callable[[], Awaitable[str]], str]] = {
    "aci_critical": (aci_critical, "ACI critical/major faults poller"),
    "avi_critical": (avi_critical, "Avi VS down/degraded poller"),
    "grafana_critical": (grafana_critical, "Grafana active alerts reconcile"),
    "smb_index": (smb_index, "SMB share incremental indexer (SHA-256)"),
    "nightly_audit": (nightly_audit, "Nightly infrastructure & drift audit"),
    "proactive_insights": (proactive_insights, "Proactive insights: recurring, trends, capacity, unplanned changes"),
    "environment_digest": (environment_digest, "Hebrew environment digest email (Exchange relay)"),
}

log = logging.getLogger("mamba.jobs")


async def run_job(job_id: str, *, force: bool = False) -> None:
    fn, _ = JOBS[job_id]
    async with session_scope() as s:
        row = await s.get(WatcherJob, job_id)
        if row is not None and not row.enabled and not force:
            return
    await get_bus().publish("job.started", {"job": job_id})
    await get_bus().set_state(f"job_running:{job_id}", True, ttl_s=600)
    t0 = time.perf_counter()
    try:
        status = "ok: " + await fn()
    except Exception as exc:
        log.exception("job %s failed", job_id)
        status = f"error: {type(exc).__name__}: {exc}"
    ms = int((time.perf_counter() - t0) * 1000)
    await get_bus().set_state(f"job_running:{job_id}", False, ttl_s=5)
    async with session_scope() as s:
        row = await s.get(WatcherJob, job_id) or WatcherJob(id=job_id, description=JOBS[job_id][1])
        row.last_run = datetime.now(UTC)
        row.last_status, row.last_duration_ms = status[:500], ms
        s.add(row)
        await s.commit()
    await get_bus().publish("job.finished", {"job": job_id, "status": status[:200], "ms": ms})
