"""Alert correlation: which open alerts are one problem, and what probably started it.

Deterministic and explainable, so an engineer can check every link:

1. Each verified alert gets *anchors*: the fabric node it is on (APIC fault DN node-<id>, or a
   Grafana `device` label resolved to the node through the fabric inventory, per site), the
   tenant objects in its DN (BD, EPG, application profile), the Avi virtual service and its pool,
   and the EPGs where that pool's members are learned in the fabric.
2. Alerts that share an anchor and started within `correlation_window_h` of each other form one
   incident (union-find), with the shared anchors as the stated reason.
3. APIC configuration changes (audit log) made up to `correlation_change_lead_min` minutes before
   an incident started, on one of its anchors, are listed as possible triggers.

Nothing here is decided by the model; The Watcher reads the result through a tool and explains it.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.connectors.aci_apic import ApicFabric
from app.connectors.avi_lb import AviClient
from app.models import Alert, AlertSource, AlertState

log = logging.getLogger("mamba.correlate")

_NODE = re.compile(r"/node-(\d+)/")
_TENANT_OBJ = re.compile(r"/(BD|epg|ap|brc|out|ctx)-([^/\]]+)")
_IFACE = re.compile(r"\[(eth\d+/\d+(?:/\d+)?)\]")
# fabric-wide policies carry no node in their DN: link them to the kind of fault they can cause
_POLICY_HINTS = {"psuInstP": "psu", "fanInstP": "fan"}


@dataclass
class Incident:
    alerts: list[dict]
    anchors: list[str]
    started: str
    triggers: list[dict] = field(default_factory=list)

    @property
    def correlated(self) -> bool:
        return len(self.alerts) > 1 or bool(self.triggers)


def _aware(dt: datetime | None) -> datetime:
    dt = dt or datetime.now(UTC)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _ts(value: str) -> datetime | None:
    try:
        return _aware(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except (ValueError, AttributeError):
        return None


class _Union:
    def __init__(self, n: int):
        self.p = list(range(n))

    def find(self, i: int) -> int:
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def join(self, a: int, b: int) -> None:
        self.p[self.find(a)] = self.find(b)


async def anchors_for(alerts: list[Alert], apic: ApicFabric, avi: AviClient) -> list[set[str]]:
    """Anchors are strings like 'DC1:node-101', 'DC1:BD-BD_APP', 'vs:vs-payments', 'kind:psu'."""
    try:
        nodes = await apic.fabric_nodes()
    except Exception as exc:
        log.info("correlation without node names: %s", exc)
        nodes = []
    by_name: dict[str, list[dict]] = {}
    for n in nodes:
        by_name.setdefault(n["name"].lower(), []).append(n)
    pools: dict[str, Any] = {}
    vss: dict[str, Any] = {}
    if any(a.source == AlertSource.avi for a in alerts):
        try:
            pools = {f"/api/pool/{p.uuid}": p for p in await avi.pools()}
            vss = {v.name: v for v in await avi.virtual_services()}
        except Exception as exc:
            log.info("correlation without Avi pools: %s", exc)
    ep_cache: dict[str, list[dict]] = {}
    lookups_left = get_settings().correlation_max_endpoint_lookups

    out = []
    for a in alerts:
        anc: set[str] = set()
        raw = a.raw or {}
        if a.source == AlertSource.aci:
            site = raw.get("site", "")
            dn = raw.get("dn", a.object_dn)
            if m := _NODE.search(dn):
                anc.add(f"{site}:node-{m.group(1)}")
                if i := _IFACE.search(dn):
                    anc.add(f"{site}:node-{m.group(1)}:{i.group(1)}")
            for kind, name in _TENANT_OBJ.findall(dn):
                anc.add(f"{site}:{kind}-{name}")
            for hint in _POLICY_HINTS.values():
                if f"/{hint}" in dn:
                    anc.add(f"kind:{hint}:{site}")
        elif a.source == AlertSource.grafana:
            labels = raw.get("labels") or {}
            device = (labels.get("device") or a.object_dn or "").lower()
            want_site = labels.get("site", "")
            for n in by_name.get(device, []):
                if not want_site or n.get("site", "") == want_site:
                    anc.add(f"{n.get('site', '')}:node-{n['id']}")
                    if labels.get("interface"):
                        anc.add(f"{n.get('site', '')}:node-{n['id']}:{labels['interface']}")
            if device and not by_name.get(device):
                anc.add(f"device:{device}")
        elif a.source == AlertSource.avi:
            vs = vss.get(a.object_dn)
            anc.add(f"vs:{a.object_dn}")
            pool = pools.get(vs.pool_ref) if vs else None
            if pool:
                anc.add(f"pool:{pool.name}")
                for ip in pool.members[:10]:
                    if ip not in ep_cache:
                        if lookups_left <= 0:
                            continue
                        lookups_left -= 1
                        try:
                            ep_cache[ip] = await apic.find_endpoint(ip)
                        except Exception:
                            ep_cache[ip] = []
                    for ep in ep_cache[ip]:
                        for kind, name in _TENANT_OBJ.findall(ep.get("dn", "")):
                            if kind == "epg":
                                anc.add(f"{ep.get('site', '')}:epg-{name}")
        out.append(anc)
    return out


def group(anchors: list[set[str]], starts: list[datetime], window: timedelta) -> dict[int, list[int]]:
    """Alerts that share an anchor and started within `window` of each other, transitively, as one group.

    Same result as comparing every pair, in n log n: per anchor, alerts sorted by start join their neighbour
    when it is within the window (a pair within the window is always linked through the ones between)."""
    u = _Union(len(anchors))
    by_anchor: dict[str, list[int]] = {}
    for i, anc in enumerate(anchors):
        for x in anc:
            by_anchor.setdefault(x, []).append(i)
    for idx in by_anchor.values():
        idx.sort(key=lambda k: starts[k])
        for a, b in zip(idx, idx[1:], strict=False):
            if starts[b] - starts[a] <= window:
                u.join(a, b)
    groups: dict[int, list[int]] = {}
    for i in range(len(anchors)):
        groups.setdefault(u.find(i), []).append(i)
    return groups


def _change_anchors(change: dict) -> set[str]:
    site, dn = change.get("site", ""), change.get("affected", "")
    anc = {f"{site}:{k}-{n}" for k, n in _TENANT_OBJ.findall(dn + "/")}
    for m in re.finditer(r"(?:node-|paths-|hpaths-)(\d+)", dn):
        anc.add(f"{site}:node-{m.group(1)}")
    if m := re.search(r"hpaths-(\d+)_(eth\d+)_(\d+)", dn):
        anc.add(f"{site}:node-{m.group(1)}:{m.group(2)}/{m.group(3)}")
    for cls, kind in _POLICY_HINTS.items():
        if cls in dn:
            anc.add(f"kind:{kind}:{site}")
    return anc


async def correlate(session: AsyncSession, apic: ApicFabric | None = None,
                    avi: AviClient | None = None) -> list[Incident]:
    s = get_settings()
    alerts = list((await session.exec(select(Alert).where(Alert.state == AlertState.verified))).all())
    if not alerts:
        return []
    own_apic, own_avi = apic is None, avi is None
    apic = apic or ApicFabric.from_settings()
    avi = avi or AviClient.from_settings()
    try:
        anchors = await anchors_for(alerts, apic, avi)
        starts = [_aware(_ts((a.raw or {}).get("created", "") or "") or (_ts((a.raw or {}).get("starts_at", ""))
                                                                          or a.first_seen)) for a in alerts]
        window = timedelta(hours=s.correlation_window_h)
        groups = group(anchors, starts, window)

        earliest = min(starts) - timedelta(minutes=s.correlation_change_lead_min)
        try:
            changes = await apic.audit_log(earliest.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S"))
        except Exception as exc:
            log.info("correlation without the audit log: %s", exc)
            changes = []
        lead = timedelta(minutes=s.correlation_change_lead_min)

        incidents = []
        for members in groups.values():
            first = min(starts[i] for i in members)
            anc = set().union(*(anchors[i] for i in members))
            shared = (set.intersection(*(anchors[i] for i in members)) if len(members) > 1 else anc)
            triggers = []
            for c in changes:
                at = _ts(c["created"])
                hit = _change_anchors(c) & anc
                if at and hit and first - lead <= at <= first + timedelta(minutes=5):
                    triggers.append({"site": c.get("site", ""), "at": c["created"], "user": c["user"],
                                     "action": c["ind"], "object": c["affected"], "what": c["descr"],
                                     "change": c["changeSet"][:160], "on": sorted(hit),
                                     "minutes_before": int((first - at) / timedelta(minutes=1))})
            incidents.append(Incident(
                alerts=[{"id": alerts[i].id, "severity": str(alerts[i].severity), "source": str(alerts[i].source),
                         "title": alerts[i].title, "object": alerts[i].object_dn,
                         "started": starts[i].isoformat()} for i in sorted(members, key=lambda k: starts[k])],
                anchors=sorted(a for a in shared if not a.startswith("kind:")) or sorted(shared),
                started=first.isoformat(), triggers=sorted(triggers, key=lambda t: t["minutes_before"])))
        incidents.sort(key=lambda x: (not x.correlated, -len(x.alerts), x.started))
        return incidents
    finally:
        if own_apic:
            await apic.aclose()
        if own_avi:
            await avi.aclose()


# ------------------------------------------------- the worker's stored pass, read by the API and MCP --- #
# The worker recomputes incidents after the critical pollers (every MAMBA_CORRELATION_REFRESH_S) and stores them;
# /api/incidents, the MCP tool and The Watcher only read that row. A changed set of verified alerts makes the stored
# pass stale: callers still get it at once (flagged stale) and the worker is asked to recompute. Only when no
# worker is alive (tests, a stopped worker, the very first start) does a caller run one shared live pass itself.
_cache: dict[str, Any] = {"at": 0.0, "key": None, "result": None}
_running: asyncio.Task | None = None
_nudged = {"at": 0.0}
SNAPSHOT_ID = 1


async def _verified_key(session: AsyncSession) -> tuple:
    rows = (await session.exec(select(Alert.id).where(Alert.state == AlertState.verified))).all()
    return tuple(sorted(rows))


def _key_hash(key: tuple) -> str:
    import hashlib

    return hashlib.sha256(",".join(map(str, key)).encode()).hexdigest()[:32]


def _from_rows(rows: list[dict]) -> list[Incident]:
    return [Incident(alerts=r.get("alerts") or [], anchors=r.get("anchors") or [], started=r.get("started", ""),
                     triggers=r.get("triggers") or []) for r in rows]


async def _worker_alive() -> bool:
    from app.events import get_bus

    return bool((await get_bus().get_state("worker")).get("worker"))


async def _nudge_worker() -> None:
    """Ask the worker for a fresh pass (at most every 30 s, however many tabs poll)."""
    if time.monotonic() - _nudged["at"] < 30:
        return
    _nudged["at"] = time.monotonic()
    try:
        import json

        from app.events import get_bus

        r = await get_bus()._r()
        if r is not None:
            await r.rpush("mamba:commands", json.dumps({"run": "incidents", "by": "dashboard"}))
    except Exception as exc:
        log.debug("could not ask the worker for a correlation pass: %s", exc)


async def store(session: AsyncSession, incidents: list[Incident], key: tuple, ms: int = 0, error: str = "") -> None:
    from app.models import IncidentSnapshot

    row = await session.get(IncidentSnapshot, SNAPSHOT_ID) or IncidentSnapshot(id=SNAPSHOT_ID)
    row.computed_at = datetime.now(UTC)
    row.alert_key = _key_hash(key)
    row.incidents = [{**i.__dict__} for i in incidents]
    row.duration_ms, row.error = ms, error[:500]
    session.add(row)
    await session.commit()


async def refresh(session: AsyncSession) -> tuple[list[Incident], int]:
    """The worker's pass: correlate live and store the result. Returns (incidents, milliseconds)."""
    key = await _verified_key(session)
    t0 = time.perf_counter()
    result = await correlate(session)
    ms = int((time.perf_counter() - t0) * 1000)
    await store(session, result, key, ms)
    _cache.update(at=time.monotonic(), key=key, result=result)
    return result, ms


async def snapshot(session: AsyncSession) -> dict[str, Any] | None:
    """The stored pass as the API shows it: when it was computed and whether the alerts changed since."""
    from app.models import IncidentSnapshot

    row = await session.get(IncidentSnapshot, SNAPSHOT_ID)
    if row is None:
        return None
    key = await _verified_key(session)
    return {"computed_at": _aware(row.computed_at).isoformat(), "stale": row.alert_key != _key_hash(key),
            "duration_ms": row.duration_ms, "incidents": _from_rows(row.incidents or [])}


async def cached(session: AsyncSession) -> tuple[list[Incident], bool]:
    """Incidents for the dashboard, MCP and The Watcher. Returns (incidents, stale)."""
    snap = await snapshot(session)
    if snap is not None and (not snap["stale"] or await _worker_alive()):
        if snap["stale"]:
            await _nudge_worker()
        return snap["incidents"], snap["stale"]
    return await _live_cached(session)


async def _live_cached(session: AsyncSession) -> tuple[list[Incident], bool]:
    """No worker to ask: one live pass shared by every caller for `correlation_cache_s`, recomputed early when the
    set of verified alerts changes. A pass that takes longer than `correlation_timeout_s` keeps running in the
    background; meanwhile callers get the last result (stale)."""
    global _running
    s = get_settings()
    key = await _verified_key(session)
    fresh = time.monotonic() - _cache["at"] < s.correlation_cache_s
    if _cache["result"] is not None and fresh and _cache["key"] == key:
        return _cache["result"], False
    # one pass at a time, however many tabs poll (no await between the check and the start: no lock needed)
    loop = asyncio.get_running_loop()
    if _running is None or _running.done() or _running.get_loop() is not loop:
        _running = loop.create_task(_compute(key))
    task = _running
    try:
        return await asyncio.wait_for(asyncio.shield(task), s.correlation_timeout_s), False
    except TimeoutError:
        log.info("correlation still running after %.0fs: serving the last result", s.correlation_timeout_s)
        return list(_cache["result"] or []), True


async def _compute(key: tuple) -> list[Incident]:
    from app.db import session_scope

    async with session_scope() as session:
        t0 = time.perf_counter()
        result = await correlate(session)
        await store(session, result, key, int((time.perf_counter() - t0) * 1000))
    _cache.update(at=time.monotonic(), key=key, result=result)
    return result


def reset_cache() -> None:
    _cache.update(at=0.0, key=None, result=None)
    _nudged["at"] = 0.0
