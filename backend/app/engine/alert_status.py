"""What stands behind the Critical panel: which sources were actually read (H4), and which alerts the team has
already taken (acknowledged, or inside a maintenance window: N2).

* Source reads: every critical poller records, per APIC site / Avi controller / Grafana, when it last read it
  successfully and since when it fails. "No alerts" is only an all-clear for the sources that were read.
* Acknowledge: "known, owned by Dana until 18:00". The alert stays listed, greyed, with who owns it. It ends at
  the time given, or when the alert clears (a later recurrence is new again).
* Maintenance window: a site, a source or objects matching a text, for a time span, with a reason. Matching
  alerts are shown greyed instead of as new criticals, and The Watcher knows they are expected.

Nothing here hides an alert or changes how it is verified: it only says who already knows.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import Alert, AlertAck, MaintenanceWindow, SourceRead

log = logging.getLogger("mamba.alert_status")

KIND_LABEL = {"aci": "ACI", "avi": "Avi", "grafana": "Grafana"}


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)


# -------------------------------------------------------------------------------------- source reads ---- #
async def record_reads(kind: str, sites: list[str], errors: dict[str, str], *, off: str = "",
                       fatal: str = "") -> None:
    """After a poll: `sites` were meant to be read, `errors` (site -> reason) were not. `off` = not configured
    (with the reason); `fatal` = the whole poll failed before reading any site."""
    from app.db import session_scope

    now = datetime.now(UTC)
    single = len(sites) <= 1
    async with session_scope() as s:
        seen = set()
        if off or not sites:
            keys = [(f"{kind}:", "")]
        else:
            keys = [(f"{kind}:{name}", name) for name in sites]
        for key, name in keys:
            seen.add(key)
            row = await s.get(SourceRead, key) or SourceRead(key=key, kind=kind, site=name)
            row.last_try_at = now
            err = fatal or errors.get(name) or (errors.get("main") if single else None) or ""
            if off or not sites:
                row.state, row.error, row.failing_since = "off", off or "not configured", None
            elif err:
                row.state, row.error = "failing", err[:300]
                row.failing_since = row.failing_since or now
            else:
                row.state, row.error, row.failing_since, row.last_ok_at = "ok", "", None, now
            s.add(row)
        # sites removed from the Sites page (or a switch between one and several) stop being shown
        for old in (await s.exec(select(SourceRead).where(SourceRead.kind == kind))).all():
            if old.key not in seen:
                await s.delete(old)
        await s.commit()


async def sources(session: AsyncSession) -> list[dict[str, Any]]:
    rows = (await session.exec(select(SourceRead).order_by(SourceRead.kind, SourceRead.site))).all()
    order = {"aci": 0, "avi": 1, "grafana": 2}
    per_kind: dict[str, int] = {}
    for r in rows:
        per_kind[r.kind] = per_kind.get(r.kind, 0) + 1
    out = []
    for r in sorted(rows, key=lambda r: (order.get(r.kind, 9), r.site)):
        named = per_kind[r.kind] > 1 and r.site  # one Avi or one Grafana: just "Avi", not "Avi main"
        out.append({"key": r.key, "kind": r.kind, "site": r.site,
                    "label": KIND_LABEL.get(r.kind, r.kind) + (f" {r.site}" if named else ""),
                    "state": r.state, "error": r.error,
                    "last_ok_at": _iso(r.last_ok_at), "last_try_at": _iso(r.last_try_at),
                    "failing_since": _iso(r.failing_since)})
    return out


def _iso(dt: datetime | None) -> str | None:
    dt = _aware(dt)
    return dt.isoformat() if dt else None


# ------------------------------------------------------------------------------------ acknowledgements --- #
async def acknowledge(session: AsyncSession, alert: Alert, by: str, owner: str = "", note: str = "",
                      until: datetime | None = None) -> AlertAck:
    row = (await session.exec(select(AlertAck).where(AlertAck.fingerprint == alert.fingerprint))).first()
    row = row or AlertAck(fingerprint=alert.fingerprint)
    row.owner, row.note, row.by = (owner or by)[:120], note[:500], by[:120]
    row.at, row.until = datetime.now(UTC), _aware(until)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def unacknowledge(session: AsyncSession, alert: Alert) -> bool:
    row = (await session.exec(select(AlertAck).where(AlertAck.fingerprint == alert.fingerprint))).first()
    if row is None:
        return False
    await session.delete(row)
    await session.commit()
    return True


async def clear_acks(session: AsyncSession, fingerprints: list[str]) -> int:
    """Alerts that cleared: their acknowledgement ends with them (a recurrence is new again)."""
    if not fingerprints:
        return 0
    rows = (await session.exec(select(AlertAck).where(AlertAck.fingerprint.in_(fingerprints)))).all()  # type: ignore[union-attr]
    for r in rows:
        await session.delete(r)
    if rows:
        await session.commit()
    return len(rows)


# -------------------------------------------------------------------------------- maintenance windows --- #
def window_matches(w: MaintenanceWindow, alert: Alert) -> bool:
    site = str((alert.raw or {}).get("site") or "")
    if w.source and w.source != str(alert.source):
        return False
    if w.site and w.site.lower() != site.lower():
        return False
    if w.match:
        hay = f"{alert.object_dn}\n{alert.title}".lower()
        if w.match.lower() not in hay:
            return False
    return bool(w.source or w.site or w.match)


async def active_windows(session: AsyncSession, at: datetime | None = None) -> list[MaintenanceWindow]:
    at = at or datetime.now(UTC)
    rows = (await session.exec(select(MaintenanceWindow).where(MaintenanceWindow.cancelled == False))).all()  # noqa: E712
    return [w for w in rows if _aware(w.starts_at) <= at < _aware(w.ends_at)]


async def windows(session: AsyncSession, include_past_h: int = 24) -> list[MaintenanceWindow]:
    since = datetime.now(UTC) - timedelta(hours=include_past_h)
    rows = (await session.exec(select(MaintenanceWindow).order_by(MaintenanceWindow.starts_at))).all()
    return [w for w in rows if not w.cancelled and _aware(w.ends_at) >= since]


def window_dict(w: MaintenanceWindow) -> dict[str, Any]:
    now = datetime.now(UTC)
    st, en = _aware(w.starts_at), _aware(w.ends_at)
    return {"id": w.id, "site": w.site, "source": w.source, "match": w.match, "reason": w.reason,
            "starts_at": st.isoformat(), "ends_at": en.isoformat(), "created_by": w.created_by,
            "state": "active" if st <= now < en else ("planned" if now < st else "ended")}


async def quiet_info(session: AsyncSession, alerts: list[Alert]) -> dict[int, dict[str, Any]]:
    """alert id -> {"ack": {...}} and/or {"maintenance": {...}} for the alerts the team has already taken."""
    now = datetime.now(UTC)
    fps = [a.fingerprint for a in alerts]
    acks = {}
    if fps:
        for r in (await session.exec(select(AlertAck).where(AlertAck.fingerprint.in_(fps)))).all():  # type: ignore[union-attr]
            if r.until is None or _aware(r.until) > now:
                acks[r.fingerprint] = r
    wins = await active_windows(session, now)
    out: dict[int, dict[str, Any]] = {}
    for a in alerts:
        d: dict[str, Any] = {}
        if (r := acks.get(a.fingerprint)) is not None:
            d["ack"] = {"owner": r.owner, "note": r.note, "by": r.by, "at": _iso(r.at), "until": _iso(r.until)}
        if (w := next((w for w in wins if window_matches(w, a)), None)) is not None:
            d["maintenance"] = {"id": w.id, "reason": w.reason, "ends_at": _iso(w.ends_at),
                                "scope": " ".join(x for x in (w.source, w.site, w.match) if x)}
        if d and a.id is not None:
            out[a.id] = d
    return out
