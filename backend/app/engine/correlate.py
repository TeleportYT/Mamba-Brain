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

import logging
import re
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
        u = _Union(len(alerts))
        for i in range(len(alerts)):
            for j in range(i + 1, len(alerts)):
                if anchors[i] & anchors[j] and abs(starts[i] - starts[j]) <= window:
                    u.join(i, j)
        groups: dict[int, list[int]] = {}
        for i in range(len(alerts)):
            groups.setdefault(u.find(i), []).append(i)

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
