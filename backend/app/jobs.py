"""Background job bodies shared by the worker's scheduler and "Run now"."""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlmodel import delete, select

from app.config import get_settings as get_settings_cached
from app.connectors.aci_apic import ApicFabric
from app.connectors.avi_lb import AviClient
from app.connectors.grafana import GrafanaClient
from app.db import session_scope
from app.engine import critical_triage as triage
from app.engine.nightly_audit import run_audit
from app.engine.runlog import Recorder, plural, rec, recording
from app.events import get_bus
from app.ingestion.smb_watcher import index_once
from app.models import AlertSource, JobRun, WatcherJob


async def _poll(source: AlertSource, what: str, obs: list[triage.Observation], unread=None) -> str:
    """Apply one poll and describe it in plain words: what is active, what changed, and why something
    is held back (pending confirmation or suppressed as flapping)."""
    from app.config import get_settings
    from app.models import Alert, AlertState, PastIncident

    r = rec()
    cfg = get_settings()
    async with session_scope() as s:
        before = {a.fingerprint: a.state for a in (await s.exec(select(Alert).where(Alert.source == source))).all()}
        with r.timed("Verify against earlier polls (noise filter)",
                     f"verified after {cfg.flap_confirm_polls} polls in a row; suppressed when it flaps more than "
                     f"{cfg.flap_max_transitions} times in {cfg.flap_window_minutes} min") as st:
            stats = await triage.ingest(s, source, obs, unread=unread)
            st["count"] = len(obs)
        r.stats = dict(stats)
        rows = (await s.exec(select(Alert).where(Alert.source == source))).all()
        cleared_fps = [a.fingerprint for a in rows if a.state == AlertState.resolved
                       and before.get(a.fingerprint) not in (None, AlertState.resolved)]
        past: dict[str, int] = {}
        if cleared_fps:
            for p in (await s.exec(select(PastIncident).where(PastIncident.fingerprint.in_(cleared_fps))  # type: ignore[union-attr]
                                   .order_by(PastIncident.id))).all():
                past[p.fingerprint] = p.id  # newest wins
            from app.engine import alert_status

            await alert_status.clear_acks(s, cleared_fps)  # an acknowledgement ends when its alert clears
    order = {"new": 0, "came back": 1, "now verified": 2, "now suppressed": 3, "cleared": 4}
    counts = {"new": 0, "came back": 0, "now verified": 0, "now suppressed": 0, "cleared": 0}
    active = {"verified": 0, "pending": 0, "suppressed": 0}
    items = []
    for a in rows:
        prev, now = before.get(a.fingerprint), a.state
        if now == AlertState.resolved and prev in (None, AlertState.resolved):
            continue
        if prev is None:
            change = "new"
        elif prev == AlertState.resolved:
            change = "came back"
        elif now == AlertState.resolved:
            change = "cleared"
        elif now != prev and now in (AlertState.verified, AlertState.suppressed):
            change = f"now {now}"
        else:
            change = f"still {now}"
        if change in counts:
            counts[change] += 1
        if now != AlertState.resolved:
            active[str(now)] = active.get(str(now), 0) + 1
        items.append((order.get(change, 9), SEV_ORDER.get(str(a.severity), 9), change, a))
    items.sort(key=lambda x: (x[0], x[1], x[3].title))
    for _, _, change, a in items:
        site = str((a.raw or {}).get("site") or "")
        obj = a.object_dn[len(site) + 1:] if site and a.object_dn.startswith(site + ":") else a.object_dn
        link = ({"kind": "past_incident", "id": past[a.fingerprint]} if a.fingerprint in past else None) \
            if change == "cleared" else {"kind": "alert", "id": a.id}
        r.finding(severity=str(a.severity), title=a.title, object=obj, site=site, category=str(source),
                  change=change, detail=a.detail, link=link,
                  evidence={"verification": a.verification, "state": str(a.state), "first_seen": a.first_seen,
                            "last_seen": a.last_seen, "polls_in_a_row": a.consecutive_seen,
                            "up_down_changes_recent": len(a.transitions or [])})
    n_active = sum(active.values())
    head = (f"{plural(n_active, 'active ' + what)}: {active['verified']} verified, "
            f"{active['pending']} waiting for confirmation, {active['suppressed']} suppressed as flapping."
            if n_active else f"No active {what}s.")
    changed = [f"{v} {k}" for k, v in counts.items() if v]
    tail = ("This poll: " + ", ".join(changed) + ".") if changed else "Nothing changed since the previous poll."
    why = (f" Suppressed means it went up and down more than {cfg.flap_max_transitions} times in "
           f"{cfg.flap_window_minutes} min; it stays out of the Critical panel until it settles."
           if active["suppressed"] or counts["now suppressed"] else "")
    kept = stats.get("unconfirmed", 0)
    if kept:
        why += (f" {plural(kept, 'alert')} of an unreachable site kept as they were (not marked cleared: "
                "the site could not be read).")
    return f"{head} {tail}{why}"


SEV_ORDER = {"critical": 0, "major": 1, "minor": 2, "warning": 3, "info": 4}


def _site_names(kind: str) -> list[str]:
    from app import sites

    return [x.name for x in sites.current(kind)]


async def aci_critical() -> str:
    from app.engine import alert_status, history

    r = rec()
    names = _site_names("apic")
    try:
        apic = ApicFabric.from_settings()
    except Exception as exc:
        await alert_status.record_reads("aci", names, {}, fatal=f"{type(exc).__name__}: {exc}")
        raise
    try:
        with r.timed("Read critical and major faults from every APIC site") as st:
            try:
                obs = await triage.collect_aci(apic)
            except Exception as exc:
                await alert_status.record_reads("aci", names, dict(apic.errors), fatal=f"{type(exc).__name__}: {exc}")
                raise
            await alert_status.record_reads("aci", names, dict(apic.errors))
            per_site = Counter(str(o.raw.get("site") or "main") for o in obs)
            st["count"] = len(obs)
            st["detail"] = ", ".join(f"{site}: {per_site.get(site if site else 'main', 0)}"
                                     for site in (apic.sites or [""]) if site not in apic.errors) or "no site answered"
        res = await _poll(AlertSource.aci, "ACI fault", obs,
                          unread=triage.unread_sites("aci:", apic.errors, apic.multi, apic.sites))
        async with session_scope() as s:
            with r.timed("Look up APIC changes just before each cleared incident (often the fix)") as st:
                st["count"] = await history.enrich(s, apic)
    finally:
        await apic.aclose()
    for site, err in apic.errors.items():
        r.step(f"Site {site} unreachable", err, ok=False)
        r.finding(severity="major", title=f"APIC site {site} could not be read", site=site, category="aci",
                  change="unreachable", detail=err, evidence={"error": err})
    if apic.errors:
        res += " Unreachable: " + "; ".join(f"{k} ({v})" for k, v in apic.errors.items()) + "."
    return res


async def avi_critical() -> str:
    from app.engine import alert_status

    r = rec()
    names = _site_names("avi")
    if not names and not get_settings_cached().demo_mode:
        await alert_status.record_reads("avi", [], {}, off="no Avi controller on the Sites page")
    avi = AviClient.from_settings()
    try:
        with r.timed("Read virtual services and pools from Avi", "down = OPER_DOWN, degraded = health below 60") as st:
            try:
                obs = await triage.collect_avi(avi)
            except Exception as exc:
                if names:
                    await alert_status.record_reads("avi", names, dict(avi.errors),
                                                    fatal="" if avi.errors else f"{type(exc).__name__}: {exc}")
                raise
            if names:
                await alert_status.record_reads("avi", names, dict(avi.errors))
            st["count"] = len(obs)
    finally:
        await avi.aclose()
    res = await _poll(AlertSource.avi, "Avi virtual-service problem", obs,
                      unread=triage.unread_sites("avi:", avi.errors, avi.multi, avi.sites))
    for site, err in avi.errors.items():
        r.step(f"Avi site {site} unreachable", err, ok=False)
        r.finding(severity="major", title=f"Avi site {site} could not be read", site=site, category="avi",
                  change="unreachable", detail=err, evidence={"error": err})
    if avi.errors:
        res += " Unreachable: " + "; ".join(f"{k} ({v})" for k, v in avi.errors.items()) + "."
    return res


async def grafana_critical() -> str:
    from app.connectors.grafana import CredentialsPending
    from app.engine import alert_status

    r = rec()
    try:
        g = GrafanaClient.from_settings()
    except CredentialsPending as exc:
        await alert_status.record_reads("grafana", [], {}, off=str(exc))
        # Not an error worth a traceback every 2 minutes: the site has not stored a Grafana login yet.
        log.info("grafana_critical skipped: %s", exc)
        r.step("Grafana login not stored yet, skipped", str(exc), ok=True)
        return f"Skipped: {exc}."
    try:
        with r.timed("Read firing alerts from Grafana", "critical and major only") as st:
            try:
                obs = await triage.collect_grafana(g)
            except Exception as exc:
                await alert_status.record_reads("grafana", ["main"], {}, fatal=f"{type(exc).__name__}: {exc}")
                raise
            await alert_status.record_reads("grafana", ["main"], {})
            st["count"] = len(obs)
    finally:
        await g.aclose()
    return await _poll(AlertSource.grafana, "Grafana alert", obs)


async def smb_index() -> str:
    from app.models import Document

    r = rec()
    t0 = datetime.now(UTC)
    async with session_scope() as s:
        with r.timed("Walk the sources and hash every new or changed file (SHA-256)") as st:
            stats = await index_once(s)
            st["count"] = stats.scanned
        r.step("Indexed new or changed files", count=stats.indexed)
        r.step("Unchanged (same hash, skipped)", count=stats.unchanged)
        r.step("Removed (gone from the share)", count=stats.removed)
        if stats.protected:
            r.step("Kept, not removed: a folder on the way could not be listed this time",
                   count=stats.protected, ok=False)
        r.step("Failed to parse", count=stats.failed, ok=not stats.failed)
        if stats.awaiting or stats.queued:
            r.step("Waiting for approval on the Sources page (not learned yet)", count=stats.awaiting)
        if stats.rejected:
            r.step("Turned down earlier and unchanged (not learned)", count=stats.rejected)
        from app.ingestion.embedder import embedder_status, reembed_stale

        with r.timed("Re-embed documents made by another search model (stored text, no re-read)") as st:
            re_emb = await reembed_stale(s)
            st["count"] = re_emb["documents"]
            if re_emb["waiting"]:
                st["detail"] = f"{re_emb['waiting']} more on the next sync"
        emb = embedder_status(load=True)
        if emb["fallback"]:
            r.step("Search model bge-m3 did not load: indexing with the hash fallback (much weaker search)",
                   emb["fallback"], ok=False)
        r.stats = {**stats.__dict__, "reembedded": re_emb, "embedder": emb["active"]}
        docs = (await s.exec(select(Document).where(Document.indexed_at >= t0))).all() if stats.indexed else []
        failed = (await s.exec(select(Document).where(Document.error != ""))).all() if stats.failed else []
    for d in failed:
        r.finding(severity="warning", title=f"Could not index {d.title or d.path}", object=d.path,
                  category="document", change="failed", detail=d.error, evidence={"type": d.doc_type})
    for d in docs:
        if not d.error:
            r.finding(severity="info", title=f"Indexed {d.title or d.path}", object=d.path, category="document",
                      change="indexed", evidence={"type": d.doc_type, "language": d.language,
                                                  "chunks": d.chunk_count})
    return (f"Scanned {plural(stats.scanned, 'file')}: {stats.indexed} new or changed indexed, "
            f"{stats.unchanged} unchanged, {stats.removed} removed, {stats.failed} failed"
            + (f", {stats.protected} kept because a folder could not be listed" if stats.protected else "")
            + (f", {stats.awaiting} waiting for approval" + (f" ({stats.queued} new)" if stats.queued else "")
               if stats.awaiting else "")
            + (f", {re_emb['documents']} re-embedded with {emb['active']}" if re_emb["documents"] else "")
            + (". WARNING: bge-m3 did not load, search runs on the weak hash fallback" if emb["fallback"] else "")
            + ".")


async def nightly_audit() -> str:
    r = rec()
    async with session_scope() as s:
        run = await run_audit(s)
    if run.status != "ok":
        raise RuntimeError(f"audit run {run.id} failed: {run.status}")
    return f"Audit run {run.id}: " + describe_findings(r, "finding")


def describe_findings(r: Recorder, word: str) -> str:
    """'34 findings (3 new, 31 still open; 2 resolved since the last run): 1 critical, 5 major, ...'"""
    ch = Counter(f["change"] for f in r.findings)
    sev = Counter(f["severity"] for f in r.findings)
    total = len(r.findings) + r.dropped
    parts = [f"{v} {k}" for k, v in ch.most_common()]
    resolved = r.stats.get("resolved", 0)
    if resolved:
        parts.append(f"{resolved} resolved since the last run")
    by_sev = ", ".join(f"{sev[k]} {k}" for k in SEV_ORDER if sev.get(k))
    return plural(total, word) + (f" ({', '.join(parts)})" if parts else "") + (f": {by_sev}." if by_sev else ".")


async def environment_digest() -> str:
    from app.engine import digest

    r = rec()
    async with session_scope() as s:
        with r.timed("Gather alerts, changes and insights since the last digest") as st:
            res = await digest.run(s)
            st["detail"] = ", ".join(f"{k}: {v}" for k, v in res["counts"].items())
    r.step("Write the summary", f"by {res['summary_by']}")
    r.step("Email through the on-prem relay", ", ".join(res["to"]), count=len(res["to"]),
           ok=bool(res.get("sent", True)))
    r.stats = {"counts": res["counts"], "summary_by": res["summary_by"], "to": len(res["to"])}
    counts = ", ".join(f"{v} {k}" for k, v in res["counts"].items())
    return (f"Sent '{res['subject']}' to {plural(len(res['to']), 'recipient')}: {counts} "
            f"(summary by {res['summary_by']}).")


async def proactive_insights() -> str:
    from app.engine import insights

    r = rec()
    async with session_scope() as s:
        res = await insights.run(s)
    r.stats.update(res)
    return describe_findings(r, "insight") + f" Based on {plural(res['samples'], 'metric sample')}."


async def incidents() -> str:
    """Correlate open alerts into incidents here in the worker and store the result (handoff F14): the dashboard,
    MCP and The Watcher read the stored pass instead of crawling APIC and Avi from the web process."""
    from app.engine import correlate

    r = rec()
    async with session_scope() as s:
        with r.timed("Correlate verified alerts", "shared nodes, objects, pools; APIC changes before each") as st:
            result, ms = await correlate.refresh(s)
            st["count"] = len(result)
    linked = sum(1 for i in result if i.correlated)
    r.stats.update(incidents=len(result), correlated=linked, ms=ms)
    if not result:
        return "No verified alerts open."
    return (f"{plural(len(result), 'incident')} from the open alerts, {linked} linked "
            f"(shared object or a change before it).")


async def network_map() -> str:
    from app.engine import topology

    r = rec()
    async with session_scope() as s:
        res = await topology.discover(s)
    r.stats.update(res)
    return (f"{plural(res['items'], 'item')} on the network map ({res['new']} new, {res['gone']} no longer found): "
            f"{plural(res['site'], 'site')}, {plural(res['network'], 'network')}, {plural(res['vrf'], 'VRF')}, "
            f"{plural(res['subnet'], 'subnet')}."
            + (" Not read: " + ", ".join(res["unread"]) + "." if res["unread"] else ""))


JOBS: dict[str, tuple[Callable[[], Awaitable[str]], str]] = {
    "aci_critical": (aci_critical, "ACI critical/major faults poller"),
    "avi_critical": (avi_critical, "Avi VS down/degraded poller"),
    "grafana_critical": (grafana_critical, "Grafana active alerts reconcile"),
    "incidents": (incidents, "Incident correlation: which open alerts are one problem, and likely triggers"),
    "smb_index": (smb_index, "Document sync: shares, folders and Confluence on the Sources page (SHA-256)"),
    "nightly_audit": (nightly_audit, "Nightly infrastructure & drift audit"),
    "proactive_insights": (proactive_insights, "Proactive insights: recurring, trends, capacity, unplanned changes"),
    "network_map": (network_map, "Network map: sites, networks, VRFs and subnets on APIC and in the documents"),
    "environment_digest": (environment_digest, "Hebrew environment digest email (Exchange relay)"),
}

log = logging.getLogger("mamba.jobs")


async def run_job(job_id: str, *, force: bool = False, trigger: str = "schedule", by: str = "",
                  schedule_id: int | None = None) -> None:
    """Run a built-in job and keep a record of the run: trigger, duration, steps and findings."""
    from app.config import get_settings

    fn, _ = JOBS[job_id]
    async with session_scope() as s:
        row = await s.get(WatcherJob, job_id)
        if row is not None and not row.enabled and not force:
            return
        jr = JobRun(job_id=job_id, trigger=trigger, triggered_by=by[:120], schedule_id=schedule_id)
        s.add(jr)
        await s.commit()
        await s.refresh(jr)
        run_id = jr.id
    await get_bus().publish("job.started", {"job": job_id, "run": run_id, "trigger": trigger})
    await get_bus().set_state(f"job_running:{job_id}", True, ttl_s=600)
    t0 = time.perf_counter()
    error = ""
    with recording() as r:
        try:
            summary = await fn()
            status = "ok: " + summary
        except Exception as exc:
            log.exception("job %s failed", job_id)
            error = f"{type(exc).__name__}: {exc}"
            summary, status = "", f"error: {error}"
    ms = int((time.perf_counter() - t0) * 1000)
    await get_bus().set_state(f"job_running:{job_id}", False, ttl_s=5)
    async with session_scope() as s:
        row = await s.get(WatcherJob, job_id) or WatcherJob(id=job_id, description=JOBS[job_id][1])
        row.last_run = datetime.now(UTC)
        row.last_status, row.last_duration_ms = status[:500], ms
        s.add(row)
        jr = await s.get(JobRun, run_id)
        if jr is not None:
            jr.finished_at, jr.duration_ms = datetime.now(UTC), ms
            jr.status = "error" if error else "ok"
            jr.summary, jr.error = summary, error[:2000]
            jr.steps, jr.findings, jr.stats = r.steps, r.findings, _jsonable(r.stats)
            jr.finding_count = len(r.findings) + r.dropped
            s.add(jr)
        await s.commit()
        await prune_runs(s, job_id, get_settings().job_keep_runs)
    await get_bus().publish("job.finished", {"job": job_id, "run": run_id, "status": status[:200], "ms": ms})


async def prune_runs(session, job_id: str, keep: int) -> None:
    ids = (await session.exec(select(JobRun.id).where(JobRun.job_id == job_id)
                              .order_by(JobRun.id.desc()).offset(keep))).all()  # type: ignore[union-attr]
    if ids:
        await session.exec(delete(JobRun).where(JobRun.id.in_(ids)))  # type: ignore[union-attr]
        await session.commit()


async def mark_interrupted() -> int:
    """Runs left 'running' by a worker that stopped mid-run (restart, crash) are not running any more."""
    async with session_scope() as s:
        rows = (await s.exec(select(JobRun).where(JobRun.status == "running"))).all()
        for jr in rows:
            jr.status, jr.error = "error", "interrupted: the process stopped before the run finished"
            jr.finished_at = jr.finished_at or datetime.now(UTC)
            s.add(jr)
        await s.commit()
        return len(rows)


def _jsonable(v):
    from app.engine.runlog import _small

    return _small(v) if isinstance(v, dict) else {}
