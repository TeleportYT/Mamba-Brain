"""'Seen this before': remember every real problem that cleared and match new ones against it.

When a verified alert clears, `record()` keeps it as a PastIncident: what it was, on which object, how long
it lasted. `enrich()` later adds the APIC changes made shortly before it cleared (often the fix). The team
writes the real fix in their own words (`set_resolution`). `similar()` finds past incidents like a new alert:

* same object, same problem (it keeps coming back)          score 1.0
* same kind of problem on another object (signature)         score 0.8
* overlapping words in title and object (any system)         up to 0.6

Deterministic and explainable, so the team can see why something matched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import Alert, PastIncident

_NUM = re.compile(r"\d+")
_BRACKET = re.compile(r"\[[^\]]*\]")
_SITE = re.compile(r"^\[[^\]]+\]\s*")
_SITE_KEY = re.compile(r"^[\w-]+:(?=(?:topology|uni|comp)/)")
_CODE = re.compile(r"\bF\d{4}\b")
_WORD = re.compile(r"eth\d+/\d+(?:/\d+)?|[a-z][a-z0-9_]{2,}|\d{3,}", re.I)  # words, ports, node ids
_ID = re.compile(r"eth\d+/\d+|\d{3,}", re.I)
_STOP = {"the", "and", "for", "with", "uni", "topology", "sys", "pod", "node", "fault", "down", "phys", "pool"}
LOOKBACK_DAYS = 180


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def signature(source: str, title: str, object_dn: str) -> str:
    """The kind of problem, without which object: 'aci:F0532:topology/pod-#/node-#/sys/phys-[#]/phys'."""
    t = _SITE.sub("", title)
    code = (_CODE.search(t) or _CODE.search(object_dn))
    kind = code.group(0) if code else _NUM.sub("#", t.lower()).strip()
    dn = _SITE_KEY.sub("", object_dn)  # "DC1:topology/..." -> "topology/..."
    shape = _NUM.sub("#", _BRACKET.sub("[#]", dn.rsplit("/fault-", 1)[0]))
    return f"{source}:{kind}:{shape}"[:300]


def _words(*texts: str) -> set[str]:
    return {w.lower() for t in texts for w in _WORD.findall(t or "")} - _STOP


def record(a: Alert, now: datetime) -> PastIncident:
    start = _aware(a.first_seen)
    return PastIncident(fingerprint=a.fingerprint, signature=signature(str(a.source), a.title, a.object_dn),
                        source=str(a.source), severity=str(a.severity), title=a.title, object_dn=a.object_dn,
                        started_at=start, resolved_at=now, duration_s=max(0, int((now - start).total_seconds())))


@dataclass
class Match:
    score: float
    why: str
    incident: PastIncident
    times: int = 1
    fixes: list[str] = field(default_factory=list)


async def similar(session: AsyncSession, source: str, title: str, object_dn: str, fingerprint: str = "",
                  k: int = 3, now: datetime | None = None) -> list[Match]:
    """The closest past incidents, grouped by what matched, best first, with every recorded fix."""
    now = now or datetime.now(UTC)
    since = now - timedelta(days=LOOKBACK_DAYS)
    rows = sorted((await session.exec(select(PastIncident).where(PastIncident.resolved_at >= since))).all(),
                  key=lambda r: _aware(r.resolved_at), reverse=True)  # newest first: the latest fix leads
    sig, words = signature(source, title, object_dn), _words(title, object_dn)
    groups: dict[str, Match] = {}
    for r in rows:
        if fingerprint and r.fingerprint == fingerprint:
            key, score, why = "fp:" + r.fingerprint, 1.0, "same problem on the same object"
        elif r.signature == sig:
            where = r.object_dn or "another object"
            key, score, why = "sig:" + r.fingerprint, 0.8, f"same kind of problem on {where}"
        else:
            other = _words(r.title, r.object_dn)
            shared = words & other
            code = _CODE.search(title) or _CODE.search(object_dn)
            same_code = bool(code) and code.group(0) in r.signature
            ids = {w for w in shared if _ID.fullmatch(w)}
            if same_code and ids:  # free text naming the code and the object: "leaf-101 eth1/49 F0532"
                key, score, why = "fp:" + r.fingerprint, 0.95, "same problem on the same object (" + ", ".join(
                    sorted(ids)) + ")"
            elif same_code:
                key, score, why = "sig:" + r.fingerprint, 0.8, f"same kind of problem ({code.group(0)})"
            else:
                # overlap with the past incident's own words; one shared word only if it names the object
                cover = len(shared) / max(1, min(len(words), len(other)))
                named = any(w in r.object_dn.lower() for w in shared)
                if cover < 0.5 or not (len(shared) >= 2 or named):
                    continue
                key, score, why = "w:" + r.fingerprint, round(0.6 * min(1.0, cover), 2), \
                    "similar: " + ", ".join(sorted(shared)[:5])
        m = groups.get(key)
        if m is None:
            groups[key] = m = Match(score, why, r, 0, [])
        m.times += 1
        if _aware(r.resolved_at) > _aware(m.incident.resolved_at):
            m.incident = r
        if r.resolution and r.resolution not in m.fixes:
            m.fixes.append(r.resolution)
    return sorted(groups.values(), key=lambda m: (-m.score, -m.times, -_aware(m.incident.resolved_at).timestamp()))[:k]


def describe(m: Match) -> str:
    r = m.incident
    mins = max(1, r.duration_s // 60)
    when = _aware(r.resolved_at).strftime("%Y-%m-%d")
    out = (f"incident #{r.id}, {m.why}: '{r.title}' on {r.object_dn or '-'}, {m.times} time(s), "
           f"last cleared {when} after {mins} min")
    if m.fixes:
        out += "; fixed by: " + " | ".join(m.fixes[:3])
    elif r.changes_near:
        c = r.changes_near[0]
        out += f"; APIC change before it cleared: {c.get('user', '?')} {c.get('ind', '')} {c.get('affected', '')}"
    else:
        out += "; no fix recorded yet (ask the team to add one)"
    return out


async def set_resolution(session: AsyncSession, incident_id: int, text: str, user: str) -> PastIncident:
    r = await session.get(PastIncident, incident_id)
    if r is None:
        raise KeyError(incident_id)
    r.resolution, r.resolved_by = text.strip()[:2000], user
    session.add(r)
    await session.commit()
    await session.refresh(r)
    return r


async def enrich(session: AsyncSession, apic: Any, window_min: int = 30) -> int:
    """Attach the APIC changes made in the half hour before each new ACI incident cleared (one audit-log
    read for all of them). Non-ACI incidents are marked done as they are."""
    todo = (await session.exec(select(PastIncident).where(PastIncident.enriched == False))).all()  # noqa: E712
    if not todo:
        return 0
    aci = [r for r in todo if r.source == "aci"]
    changes: list[dict] = []
    if aci and apic is not None:
        earliest = min(_aware(r.resolved_at) for r in aci) - timedelta(minutes=window_min)
        try:
            changes = await apic.audit_log(earliest.strftime("%Y-%m-%dT%H:%M:%S"), limit=300)
        except Exception:
            changes = []
    from app.engine.correlate import _ts

    for r in todo:
        if r.source == "aci":
            end, start = _aware(r.resolved_at), _aware(r.resolved_at) - timedelta(minutes=window_min)
            near = [c for c in changes if (t := _ts(c.get("created", ""))) and start <= t <= end]
            r.changes_near = [{k: c.get(k, "") for k in ("created", "user", "ind", "affected", "descr", "site")}
                              for c in near[:5]]
        r.enriched = True
        session.add(r)
    await session.commit()
    return len(todo)


async def seed_demo(session: AsyncSession) -> int:
    """Demo/simulator only: a few weeks of synthetic history so 'seen this before' has something to find."""
    if (await session.exec(select(PastIncident))).first():
        return 0
    now = datetime.now(UTC)
    rows = [
        ("aci:DC1:topology/pod-1/node-101/sys/phys-[eth1/49]/phys/fault-F0532", "aci", "critical",
         "[DC1] F0532 interface-physical-down", "DC1:topology/pod-1/node-101/sys/phys-[eth1/49]/phys/fault-F0532",
         d, 35, fix)
        for d, fix in ((26, "Re-seated the QSFP on leaf-101 eth1/49 (field engineer)."),
                       (12, "Replaced the QSFP on leaf-101 eth1/49 under CHG0004112; errors stopped."),
                       (3, ""))
    ] + [
        ("aci:DC1:topology/pod-1/node-201/sys/phys-[eth1/50]/phys/fault-F0532", "aci", "critical",
         "[DC1] F0532 interface-physical-down", "DC1:topology/pod-1/node-201/sys/phys-[eth1/50]/phys/fault-F0532",
         40, 90, "Patch cable damaged in the DC1 R02 cable tray; replaced (Mamba, 2 h window)."),
        ("avi:vs:virtualservice-2:down", "avi", "critical", "VS vs-payments DOWN", "vs-payments", 18, 22,
         "Payments pool member 10.10.30.5 had a full disk; app team cleared logs and the health monitor recovered."),
    ]
    for fp, src, sev, title, dn, days, mins, fix in rows:
        end = now - timedelta(days=days)
        session.add(PastIncident(fingerprint=fp, signature=signature(src, title, dn), source=src, severity=sev,
                                 title=title, object_dn=dn, started_at=end - timedelta(minutes=mins), resolved_at=end,
                                 duration_s=mins * 60, resolution=fix, resolved_by="mamba" if fix else "",
                                 enriched=True))
    await session.commit()
    return len(rows)


def as_dict(m: Match) -> dict[str, Any]:
    r = m.incident
    return {"incident_id": r.id, "score": m.score, "why": m.why, "times": m.times, "title": r.title,
            "object_dn": r.object_dn, "resolved_at": _aware(r.resolved_at).isoformat(),
            "duration_min": max(1, r.duration_s // 60), "fixes": m.fixes, "changes_near": r.changes_near or []}


async def for_alert(session: AsyncSession, a: Alert, k: int = 2) -> list[Match]:
    return await similar(session, str(a.source), a.title, a.object_dn, a.fingerprint, k=k)
