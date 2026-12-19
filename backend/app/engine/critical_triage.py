"""Left panel: real-time critical alert verification & noise filter.

An observation only becomes a *verified* alert when it is
  * seen on `flap_confirm_polls` consecutive polls (or is older than that many
    poll intervals at first sight), and
  * not flapping (> `flap_max_transitions` up/down changes in `flap_window_minutes`).
Each verified alert carries a short verification note built from cross-checks
against live read-only state.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.connectors.aci_apic import ApicClient, ApicFabric, site_key
from app.connectors.avi_lb import AviClient
from app.connectors.grafana import GrafanaAlert, GrafanaClient
from app.engine import alert_email
from app.events import get_bus
from app.models import Alert, AlertEvent, AlertSource, AlertState, Severity

log = logging.getLogger("mamba.triage")

SEV_MAP = {"critical": Severity.critical, "major": Severity.major, "minor": Severity.minor,
           "warning": Severity.warning, "high": Severity.major, "info": Severity.info}


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Observation:
    fingerprint: str
    source: AlertSource
    severity: Severity
    title: str
    detail: str = ""
    object_dn: str = ""
    started: datetime | None = None
    verification: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------- collectors --- #
async def collect_aci(apic: ApicClient | ApicFabric) -> list[Observation]:
    out = []
    for f in await apic.faults(("critical", "major")):
        where = f"[{f.site}] " if f.site else ""
        started = _parse_ts(f.created)
        out.append(Observation(
            fingerprint=f"aci:{site_key(f.site, f.dn)}", source=AlertSource.aci,
            severity=SEV_MAP.get(f.severity, Severity.major),
            title=f"{where}{f.code} {f.cause or ''}".strip(), detail=f.descr, object_dn=site_key(f.site, f.dn),
            started=started,
            verification=f"APIC{' ' + f.site if f.site else ''} faultInst {f.code} lc=raised at {f.dn}",
            raw=f.__dict__,
        ))
    return out


async def collect_avi(avi: AviClient) -> list[Observation]:
    pools = {(p.site, f"/api/pool/{p.uuid}"): p for p in await avi.pools()}
    out = []
    for vs in await avi.virtual_services():
        pool = pools.get((vs.site, vs.pool_ref))
        where = f"{vs.site}: " if vs.site else ""
        fp = f"avi:{vs.site}:vs:{vs.uuid}" if vs.site else f"avi:vs:{vs.uuid}"  # single site: keys unchanged
        pool_note = f"pool {pool.name}: {pool.servers_up}/{len(pool.members)} members up" if pool else "pool unknown"
        if vs.oper_state == "OPER_DOWN":
            out.append(Observation(
                fingerprint=f"{fp}:down", source=AlertSource.avi, severity=Severity.critical,
                title=f"{where}VS {vs.name} DOWN", detail="; ".join(vs.reasons) or "oper_status OPER_DOWN",
                object_dn=vs.name, verification=f"Avi oper_status=OPER_DOWN, {pool_note}", raw=vs.__dict__,
            ))
        elif vs.health is not None and vs.health < 60:
            out.append(Observation(
                fingerprint=f"{fp}:degraded", source=AlertSource.avi, severity=Severity.major,
                title=f"{where}VS {vs.name} degraded (health {vs.health})", detail=pool_note, object_dn=vs.name,
                verification=f"Avi health_score={vs.health}, {pool_note}", raw=vs.__dict__,
            ))
    return out


def grafana_observations(alerts: list[GrafanaAlert]) -> list[Observation]:
    out = []
    for a in alerts:
        sev = SEV_MAP.get(a.severity.lower(), Severity.warning)
        if sev not in (Severity.critical, Severity.major) or a.state not in ("active", "firing"):
            continue
        out.append(Observation(
            fingerprint=f"grafana:{a.fingerprint}", source=AlertSource.grafana, severity=sev, title=a.name,
            detail=a.summary, object_dn=a.labels.get("device", ""), started=_parse_ts(a.starts_at),
            verification=f"Grafana alert active since {a.starts_at}", raw=a.__dict__,
        ))
    return out


async def collect_grafana(g: GrafanaClient) -> list[Observation]:
    return grafana_observations(await g.active_alerts())


# --------------------------------------------------------------- engine --- #
async def ingest(session: AsyncSession, source: AlertSource, observations: list[Observation],
                 *, full_snapshot: bool = True, unread: Callable[[str], bool] | None = None) -> dict[str, int]:
    """Apply one poll's observations. `full_snapshot=False` (webhooks) never
    resolves alerts that are merely absent from the payload.

    `unread(fingerprint)` is True for alerts of a site this poll could not read: their absence proves nothing,
    so they are kept as they are (counted in `unconfirmed`) instead of being resolved and remembered as a
    cleared incident. An unreachable APIC must never turn the Critical panel green."""
    s = get_settings()
    now = _now()
    window = timedelta(minutes=s.flap_window_minutes)
    stats = {"new": 0, "verified": 0, "suppressed": 0, "resolved": 0, "unconfirmed": 0}
    existing = {a.fingerprint: a for a in (await session.exec(select(Alert).where(Alert.source == source))).all()}
    seen = set()
    for ob in observations:
        if ob.fingerprint in seen:  # the same object reported twice in one poll counts once
            continue
        seen.add(ob.fingerprint)
        a = existing.get(ob.fingerprint)
        if a is None:
            a = Alert(fingerprint=ob.fingerprint, source=source, severity=ob.severity, title=ob.title,
                      detail=ob.detail, object_dn=ob.object_dn, first_seen=ob.started or now, last_seen=now,
                      consecutive_seen=1, transitions=[{"at": now.isoformat(), "to": "up"}],
                      verification=ob.verification, raw=_jsonable(ob.raw))
            stats["new"] += 1
            session.add(AlertEvent(at=now, fingerprint=ob.fingerprint, source=str(source), severity=str(ob.severity),
                                   title=ob.title, object_dn=ob.object_dn))
        else:
            if a.state == AlertState.resolved:
                a.transitions = [*a.transitions, {"at": now.isoformat(), "to": "up"}]
                a.consecutive_seen = 1
                a.first_seen = now  # re-raised: must re-earn verification
                session.add(AlertEvent(at=now, fingerprint=a.fingerprint, source=str(source), severity=str(ob.severity),
                                       title=ob.title, object_dn=ob.object_dn))
            else:
                a.consecutive_seen += 1
            a.last_seen, a.detail, a.severity, a.verification = now, ob.detail, ob.severity, ob.verification
        recent = [t for t in a.transitions if datetime.fromisoformat(t["at"]) > now - window]
        a.transitions = recent[-20:]
        old_state = a.state
        aged = (now - a.first_seen) >= timedelta(seconds=s.critical_poll_seconds * s.flap_confirm_polls)
        if len(recent) > s.flap_max_transitions:
            a.state = AlertState.suppressed
        elif a.consecutive_seen >= s.flap_confirm_polls or aged:
            a.state = AlertState.verified
        else:
            a.state = AlertState.pending
        session.add(a)
        if a.state != old_state or a.id is None:
            if a.state == AlertState.verified:
                stats["verified"] += 1
                await _emit("alert.verified", a)
                alert_email.notify(a)
            elif a.state == AlertState.suppressed:
                stats["suppressed"] += 1
                await _emit("alert.suppressed", a)
    if full_snapshot:
        for fp, a in existing.items():
            if fp not in seen and a.state != AlertState.resolved:
                if unread is not None and unread(fp):
                    stats["unconfirmed"] += 1
                    continue
                if a.state == AlertState.verified:  # a real problem that cleared: remember it ("seen this before")
                    from app.engine.history import record

                    session.add(record(a, now))
                a.state = AlertState.resolved
                a.consecutive_seen = 0
                a.transitions = [*a.transitions, {"at": now.isoformat(), "to": "down"}][-20:]
                session.add(a)
                stats["resolved"] += 1
                await _emit("alert.resolved", a)
    await session.commit()
    return stats


def unread_sites(prefix: str, errors: dict[str, str], multi: bool,
                 sites: list[str] | None = None) -> Callable[[str], bool] | None:
    """The `unread` test for `ingest` after a poll in which the sites in `errors` failed.

    With several sites, fingerprints carry the site (`aci:<site>:<dn>`, `avi:<site>:vs:<uuid>`); with one site
    they don't, and a failed read means nothing at all was read."""
    if not errors:
        return None
    if not multi or (sites and set(sites) <= set(errors)):  # nothing at all was read
        return lambda fp: True
    heads = tuple(f"{prefix}{site}:" for site in errors)
    return lambda fp: fp.startswith(heads)


async def resolve_fingerprints(session: AsyncSession, fingerprints: list[str]) -> int:
    n = 0
    for fp in fingerprints:
        a = (await session.exec(select(Alert).where(Alert.fingerprint == fp))).first()
        if a and a.state != AlertState.resolved:
            if a.state == AlertState.verified:
                from app.engine.history import record

                session.add(record(a, _now()))
            a.state = AlertState.resolved
            a.consecutive_seen = 0
            a.transitions = [*(a.transitions or []), {"at": _now().isoformat(), "to": "down"}][-20:]
            session.add(a)
            n += 1
            await _emit("alert.resolved", a)
    await session.commit()
    return n


async def _emit(kind: str, a: Alert) -> None:
    await get_bus().publish(kind, {"fingerprint": a.fingerprint, "source": a.source, "severity": a.severity,
                                   "title": a.title, "object": a.object_dn})


def _parse_ts(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _jsonable(d: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in d.items()
            if isinstance(v, (str, int, float, bool, list, dict, type(None), datetime))}
