"""System health: one page that says whether Mamba itself is working, so nobody has to read logs.

GET  /api/system/health      live checks (cached 20 s): vault, database, Redis, worker, search model, AI API,
                             every source the jobs read (per site), demo mode, disk, plus the last full self-check
POST /api/system/selfcheck   (admin) run the full self-check in the background (`python -m app.selfcheck`
                             minus the slow model loads); its rows appear in GET when done

Nothing here returns a secret. Every check reports; none can fail the request.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends
from sqlmodel import select

from app.auth.ad_ldap import Principal, current_user, require_admin
from app.config import get_llm, get_secrets, get_settings
from app.db import session_scope
from app.events import get_bus

log = logging.getLogger("mamba.health")
router = APIRouter(prefix="/api/system", tags=["system"])

OK, WARN, FAIL, OFF = "ok", "warn", "fail", "off"
RANK = {OK: 0, OFF: 0, WARN: 1, FAIL: 2}
CACHE_S = 20

# job id -> (what the team calls it, how often it should run in seconds, or None for daily/cron)
SOURCES = {
    "aci_critical": ("ACI faults", "critical_poll_seconds"),
    "avi_critical": ("Avi virtual services", "critical_poll_seconds"),
    "grafana_critical": ("Grafana alerts", "critical_poll_seconds"),
    "smb_index": ("Documents sync", "smb_index_minutes"),
    "proactive_insights": ("Proactive insights", "insights_minutes"),
    "nightly_audit": ("Nightly audit", None),
}

_cache: tuple[float, dict[str, Any]] | None = None
_selfcheck_local: dict[str, Any] | None = None  # when there is no Redis
_selfcheck_task: asyncio.Task | None = None


def _row(group: str, name: str, status: str, detail: str, hint: str = "", **data: Any) -> dict[str, Any]:
    return {"group": group, "name": name, "status": status, "detail": detail, "hint": hint, "data": data}


async def _guard(group: str, name: str, coro, timeout: float = 10.0) -> list[dict[str, Any]]:
    try:
        out = await asyncio.wait_for(coro, timeout)
        return out if isinstance(out, list) else [out]
    except TimeoutError:
        return [_row(group, name, FAIL, f"no answer within {timeout:.0f} s")]
    except Exception as exc:
        return [_row(group, name, FAIL, f"{type(exc).__name__}: {exc}"[:300])]


# ---------------------------------------------------------------- platform -- #
async def check_vault() -> dict[str, Any]:
    import httpx

    s, sec = get_settings(), get_secrets()
    if s.demo_mode and not sec.available:
        return _row("platform", "Vault (OpenBao)", OFF, "demo mode: no vault in use")
    async with httpx.AsyncClient(timeout=5) as c:
        st = (await c.get(f"{sec.addr}/v1/sys/seal-status")).json()
    if not st.get("initialized", True):
        return _row("platform", "Vault (OpenBao)", FAIL, "not initialised",
                    "Run `docker compose up -d` in the install folder: openbao-init sets it up.")
    if st.get("sealed"):
        return _row("platform", "Vault (OpenBao)", FAIL, "sealed: no login or key can be read",
                    "openbao-unseal unseals it within seconds after a restart. If this stays red, run "
                    "`docker compose up -d` and check `docker compose logs openbao-unseal`.")
    if not sec.available:
        return _row("platform", "Vault (OpenBao)", FAIL, f"unsealed, but the backend's AppRole files are missing "
                    f"in {sec.approle_dir}", "Run `docker compose up -d` (openbao-init writes them).")
    return _row("platform", "Vault (OpenBao)", OK, f"unsealed, OpenBao {st.get('version', '')}".strip())


async def check_database() -> dict[str, Any]:
    from sqlalchemy import text

    from app.db import get_engine

    eng = get_engine()
    async with eng.connect() as c:
        await c.execute(text("SELECT 1"))
        size = None
        if eng.dialect.name == "postgresql":
            size = (await c.execute(text("SELECT pg_database_size(current_database())"))).scalar()
    return _row("platform", "Database", OK, "answering" + (f", {size / 1e9:.1f} GB" if size else ""))


async def check_redis() -> dict[str, Any]:
    r = await get_bus()._r()
    if r is None:
        return _row("platform", "Redis", FAIL, "not reachable: live updates and Run now through the worker stop",
                    "`docker compose ps redis`; `docker compose up -d`.")
    await r.ping()
    return _row("platform", "Redis", OK, "answering")


async def check_worker() -> dict[str, Any]:
    beat = (await get_bus().get_state("worker")).get("worker")
    if not beat:
        return _row("platform", "Scheduler (worker)", FAIL, "no heartbeat for 90 s: scheduled jobs are NOT running",
                    "`docker compose ps worker`; `docker compose logs worker`; `docker compose up -d`.")
    return _row("platform", "Scheduler (worker)", OK, f"alive, {beat.get('jobs', '?')} jobs scheduled",
                last_seen=beat.get("at"))


async def check_search_model() -> list[dict[str, Any]]:
    from app.ingestion.embedder import documents_by_embedder, embedder_status

    api = embedder_status()
    beat = (await get_bus().get_state("worker")).get("worker") or {}
    worker = beat.get("embedder") or {}
    want = api["configured"]
    async with session_scope() as s:
        by = await documents_by_embedder(s)
    total = sum(by.values())
    other = sum(n for e, n in by.items() if e != want)
    rows = []
    fallbacks = [(who, st["fallback"]) for who, st in (("search (API)", api), ("indexing (worker)", worker))
                 if st.get("fallback")]
    if want == "hash":
        rows.append(_row("knowledge", "Search model", WARN, "MAMBA_EMBEDDER=hash: the weak dev embedder",
                         "Set MAMBA_EMBEDDER=bge-m3 in .env and run `docker compose up -d`.", documents=by))
    elif fallbacks:
        rows.append(_row("knowledge", "Search model", FAIL,
                         "bge-m3 did not load for " + "; ".join(f"{w} ({why})" for w, why in fallbacks)
                         + ". Search runs on the weak hash fallback.",
                         "Check that models/bge-m3 from the bundle is in the install folder, then "
                         "`docker compose up -d`. Documents are re-embedded automatically once it loads.",
                         documents=by))
    elif other:
        rows.append(_row("knowledge", "Search model", WARN,
                         f"bge-m3; {other} of {total} documents were made by another model and are being "
                         "re-embedded (each docs sync converts a batch)", documents=by))
    else:
        loaded = api["active"] or worker.get("active")
        rows.append(_row("knowledge", "Search model", OK,
                         f"{want}{'' if loaded else ' (not loaded yet)'}, all {total} documents match", documents=by))
    return rows


async def check_llm() -> dict[str, Any]:
    llm = get_llm()
    if llm.provider == "stub":
        return _row("platform", "AI API", WARN, "MAMBA_LLM_PROVIDER=stub: answers are placeholders",
                    "Set MAMBA_LLM_PROVIDER=openai_compat and the AI API settings in .env.")
    h = await llm.health()
    if not h["ok"]:
        return _row("platform", "AI API", FAIL, f"answering, but model {llm.model} is not served",
                    "Fix MAMBA_LLM_MODEL (served: " + ", ".join(map(str, h["models"][:8])) + ").")
    return _row("platform", "AI API", OK, f"answering, {llm.model} served",
                hint="This checks the model list only. The full self-check also asks a question.")


def check_demo() -> dict[str, Any] | None:
    if not get_settings().demo_mode:
        return None
    return _row("platform", "Demo mode", WARN, "ON: sample data and demo logins, real systems and AD are not used",
                "Set MAMBA_DEMO_MODE=false in .env and run `docker compose up -d`.")


def check_disk() -> dict[str, Any]:
    u = shutil.disk_usage("/")
    pct = u.used / u.total * 100
    st = FAIL if pct >= 95 else WARN if pct >= 85 else OK
    return _row("platform", "Disk", st, f"{pct:.0f}% used, {u.free / 1e9:.0f} GB free",
                "" if st == OK else "Free space on the Docker disk (old bundles, `docker image prune`).")


BACKUP_STATUS = "/run/mamba-backup/backup.json"  # the `backup` service's status volume, mounted read-only


def check_backup() -> dict[str, Any]:
    """The last scheduled backup, as the `backup` service wrote it (offline/backup-loop.sh)."""
    import json

    name = "Backups"
    hint = "See `docker compose logs backup`; restore with offline/restore.sh (docs/ONPREM-INSTALL.md)."
    try:
        with open(BACKUP_STATUS, encoding="utf-8") as f:
            st = json.load(f)
    except FileNotFoundError:
        if get_settings().demo_mode:
            return _row("platform", name, OFF, "no scheduled backups in demo mode")
        return _row("platform", name, WARN, "no scheduled backup service is running",
                    "Start it with `docker compose up -d` (service `backup`), or back up by hand with "
                    "offline/backup.sh.")
    except (OSError, ValueError) as e:
        return _row("platform", name, WARN, f"cannot read the backup status: {e}"[:200], hint)
    if st.get("disabled"):
        if st.get("error"):
            return _row("platform", name, FAIL, st["error"][:200], "Set MAMBA_BACKUP_TIME=HH:MM in .env.")
        return _row("platform", name, OFF, "scheduled backups are off (MAMBA_BACKUP_TIME=off)")
    if st.get("scheduled"):
        return _row("platform", name, WARN, f"none yet; the first runs daily at {st.get('time', '?')}", hint,
                    next=st.get("next"))
    try:
        at = datetime.fromisoformat(str(st.get("at", "")).replace("Z", "+00:00"))
    except ValueError:
        return _row("platform", name, WARN, "the backup status has no time", hint)
    age = datetime.now(UTC) - at
    if not st.get("ok"):
        return _row("platform", name, FAIL, f"last backup failed {_ago(age)}: {st.get('error', '')}"[:300], hint,
                    last_run=at.isoformat(), next=st.get("next"))
    detail = f"last backup {_ago(age)}, {st.get('size_mb', '?')} MB in {st.get('dir', 'backups/')}"
    if age > timedelta(hours=36):
        return _row("platform", name, WARN, detail + ", later than expected", hint, last_run=at.isoformat())
    return _row("platform", name, OK, detail + f"; keeps {st.get('keep', '?')}", last_run=at.isoformat(),
                next=st.get("next"))


# ----------------------------------------------------------------- sources -- #
async def check_sources() -> list[dict[str, Any]]:
    from app.models import JobRun, WatcherJob

    s = get_settings()
    now = datetime.now(UTC)
    rows: list[dict[str, Any]] = []
    async with session_scope() as db:
        jobs = {j.id: j for j in (await db.exec(select(WatcherJob))).all()}
        for job_id, (label, every_attr) in SOURCES.items():
            j = jobs.get(job_id)
            if j is None:
                continue
            if not j.enabled:
                rows.append(_row("sources", label, OFF, "paused in the Jobs panel"))
                continue
            last = j.last_run.replace(tzinfo=UTC) if j.last_run and j.last_run.tzinfo is None else j.last_run
            status_text = j.last_status or ""
            if last is None:
                rows.append(_row("sources", label, WARN, "has not run yet"))
                continue
            age = now - last
            run = (await db.exec(select(JobRun).where(JobRun.job_id == job_id)
                                 .order_by(JobRun.id.desc()).limit(1))).first()  # type: ignore[union-attr]
            unreachable = [f for f in (run.findings if run else []) if f.get("change") == "unreachable"]
            if status_text.lower().startswith("skipped"):
                rows.append(_row("sources", label, OFF, status_text[:200], last_run=last.isoformat()))
                continue
            if status_text.startswith("error"):
                rows.append(_row("sources", label, FAIL, status_text[:300],
                                 "Open Jobs > Runs for the steps; the Sites page Test button checks a login.",
                                 last_run=last.isoformat()))
                continue
            interval = getattr(s, every_attr) if every_attr else 24 * 3600
            if every_attr and every_attr.endswith("_minutes"):
                interval *= 60
            late = age > timedelta(seconds=interval * 3 + 300)
            for f in unreachable:
                rows.append(_row("sources", f"{label}: {f.get('site') or 'site'}", FAIL,
                                 f"could not be read on the last run: {f.get('detail', '')}"[:300],
                                 "Its alerts are kept as they were (not cleared) until it answers again. "
                                 "Test it on the Sites page.", last_run=last.isoformat()))
            rows.append(_row("sources", label, WARN if late else OK,
                             (f"last run {_ago(age)}, later than expected" if late else f"last run {_ago(age)}")
                             + (f"; {len(unreachable)} site(s) unreachable" if unreachable else ""),
                             "The worker may be stopped or overloaded." if late else "",
                             last_run=last.isoformat()))
    return rows


def _ago(d: timedelta) -> str:
    m = int(d.total_seconds() // 60)
    if m < 1:
        return "just now"
    return f"{m} min ago" if m < 120 else f"{m // 60} h ago" if m < 48 * 60 else f"{m // 1440} days ago"


# --------------------------------------------------------------- endpoints -- #
async def collect() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    parts = await asyncio.gather(
        _guard("platform", "Vault (OpenBao)", check_vault()), _guard("platform", "Database", check_database()),
        _guard("platform", "Redis", check_redis()), _guard("platform", "Scheduler (worker)", check_worker()),
        _guard("platform", "AI API", check_llm(), timeout=12),
        _guard("knowledge", "Search model", check_search_model()), _guard("sources", "Sources", check_sources()))
    for p in parts:
        rows += p
    for r in (check_demo(), check_disk(), check_backup()):
        if r:
            rows.append(r)
    worst = max((RANK[r["status"]] for r in rows), default=0)
    return {"status": [OK, WARN, FAIL][worst], "checked_at": datetime.now(UTC).isoformat(), "rows": rows,
            "counts": {k: sum(1 for r in rows if r["status"] == k) for k in (OK, WARN, FAIL, OFF)},
            "version": os.environ.get("MAMBA_APP_VERSION", "dev")}


async def _last_selfcheck() -> dict[str, Any] | None:
    st = (await get_bus().get_state("selfcheck")).get("selfcheck")
    return st or _selfcheck_local


@router.get("/health")
async def health(_: Principal = Depends(current_user)):
    global _cache
    if _cache is None or time.monotonic() - _cache[0] > CACHE_S:
        _cache = (time.monotonic(), await collect())
    running = _selfcheck_task is not None and not _selfcheck_task.done()
    return {**_cache[1], "selfcheck": await _last_selfcheck(), "selfcheck_running": running}


async def _run_selfcheck(by: str) -> None:
    global _selfcheck_local
    from app import selfcheck as sc

    started = datetime.now(UTC)
    try:
        try:
            from app import sites

            await sites.refresh()
        except Exception:
            pass
        # the CLI's checks, minus the slow model loads (the search model row above covers bge-m3) and AD,
        # which needs a password
        checks = [("tls-ca-bundle", sc.check_tls_bundle()), ("openbao", sc.check_openbao()),
                  ("postgres", sc.check_postgres()), ("redis", sc.check_redis()), ("llm", sc.check_llm()),
                  *sc._apic_checks(), ("avi", sc.check_avi()), ("grafana", sc.check_grafana()),
                  ("ndo", sc.check_ndo()), ("integrations", sc.check_integrations()), ("smb", sc.check_smb())]
        results = [asdict(await sc._timed(n, c)) for n, c in checks]
    except Exception as exc:  # pragma: no cover - the checks catch their own errors
        results = [{"name": "selfcheck", "status": "FAIL", "detail": f"{type(exc).__name__}: {exc}", "ms": 0,
                    "data": {}}]
    out = {"by": by, "started_at": started.isoformat(), "finished_at": datetime.now(UTC).isoformat(),
           "results": [{k: v for k, v in r.items() if k != "data"} for r in results]}
    _selfcheck_local = out
    await get_bus().set_state("selfcheck", out, ttl_s=30 * 24 * 3600)


@router.post("/selfcheck")
async def run_selfcheck(admin: Principal = Depends(require_admin)):
    global _selfcheck_task
    if _selfcheck_task is None or _selfcheck_task.done():
        _selfcheck_task = asyncio.create_task(_run_selfcheck(admin.username))
    return {"running": True}
