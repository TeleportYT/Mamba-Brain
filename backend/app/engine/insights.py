"""Proactive L3 insights: The Watcher notices problems nobody asked about.

Every hour (job `proactive_insights`) it records a few counts per site and controller (MetricSample: counts
only, they never leave on-prem) and looks for:

  * recurring alerts: the same alert raised again and again (AlertEvent keeps weeks, not just the flap window)
  * trends: a count that keeps rising (critical/major faults, endpoints, EPGs, Avi services down, ...)
  * capacity: a count projected to reach a limit you set (MAMBA_CAPACITY_LIMITS) within N days
  * unplanned changes: APIC configuration changes outside the change windows you set (MAMBA_CHANGE_WINDOWS)

Findings land in the Suggestions panel (category insight_*), in the environment digest and in The Watcher's
audit_findings tool, with the numbers that back them. Like the nightly audit, every check is a pure function,
reruns update the same suggestion instead of duplicating it, a human's Dismiss/Assign is kept, and an insight
that no longer holds is marked resolved. Expiring certificates, drift and single-member pools stay in the
nightly audit.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.connectors.aci_apic import ApicFabric
from app.connectors.avi_lb import AviClient
from app.engine.nightly_audit import Finding
from app.engine.runlog import rec
from app.events import get_bus
from app.models import AlertEvent, MetricSample, Severity, Suggestion, SuggestionStatus

log = logging.getLogger("mamba.insights")

PREFIX = "insight_"
# metric -> (plain name, minimum absolute rise before a percentage counts)
METRICS: dict[str, tuple[str, float]] = {
    "aci.faults.critical": ("critical ACI faults", 3),
    "aci.faults.major": ("major ACI faults", 10),
    "aci.endpoints": ("learned endpoints", 500),
    "aci.epgs": ("EPGs", 50),
    "aci.bds": ("bridge domains", 30),
    "aci.contracts": ("contracts", 30),
    "aci.nodes_inactive": ("inactive fabric nodes", 1),
    "avi.vs_down": ("Avi virtual services down", 1),
    "avi.pools_degraded": ("Avi pools with members down", 2),
}
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


# ------------------------------------------------------------- sampling --- #
async def sample(apic: ApicFabric, avi: AviClient | None) -> list[MetricSample]:
    """One round of counts. Small GETs (APIC count queries, cached), never full object dumps."""
    now = datetime.now(UTC)
    out: list[MetricSample] = []

    def add(metric: str, per_site: dict[str, int]) -> None:
        out.extend(MetricSample(at=now, metric=metric, scope=site, value=float(n)) for site, n in per_site.items())

    for metric, cls, flt in (("aci.faults.critical", "faultInst", 'eq(faultInst.severity,"critical")'),
                             ("aci.faults.major", "faultInst", 'eq(faultInst.severity,"major")'),
                             ("aci.endpoints", "fvCEp", ""), ("aci.epgs", "fvAEPg", ""),
                             ("aci.bds", "fvBD", ""), ("aci.contracts", "vzBrCP", "")):
        try:
            add(metric, await apic.counts(cls, flt))
        except Exception as exc:
            log.info("insights: %s not sampled: %s", metric, exc)
    try:
        inactive: dict[str, int] = defaultdict(int)
        for n in await apic.fabric_nodes():
            inactive[n.get("site", "")] += int(n.get("role") != "controller" and n.get("fabricSt") not in
                                               ("active", ""))
        add("aci.nodes_inactive", dict(inactive))
    except Exception as exc:
        log.info("insights: fabric nodes not sampled: %s", exc)
    if avi is not None:
        try:
            # one sample per Avi controller (site "" when there is only one), like the APIC counts per site
            vss = await avi.virtual_services()
            # a controller that could not be read gets no sample (a 0 would look like a recovery)
            sites = {v.site for v in vss} | (set(getattr(avi, "sites", None) or [])
                                              - set(getattr(avi, "errors", None) or {}))
            if not getattr(avi, "multi", False):
                sites = {""}
            add("avi.vs_down", {site: sum(1 for v in vss if v.site == site and v.oper_state.upper().endswith("DOWN"))
                                for site in sites})
            pools = await avi.pools()
            add("avi.pools_degraded", {site: sum(1 for p in pools if p.site == site and p.members_enabled and
                                                 p.servers_up < p.members_enabled) for site in sites})
        except Exception as exc:
            log.info("insights: Avi not sampled: %s", exc)
    return out


# --------------------------------------------------------------- checks --- #
@dataclass
class Series:
    metric: str
    scope: str
    points: list[tuple[datetime, float]]  # oldest first


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def series(samples: list[MetricSample]) -> list[Series]:
    by: dict[tuple[str, str], list[tuple[datetime, float]]] = defaultdict(list)
    for s in samples:
        by[(s.metric, s.scope)].append((_aware(s.at), s.value))
    return [Series(m, sc, sorted(p)) for (m, sc), p in sorted(by.items())]


def _where(scope: str) -> str:
    return f" on site {scope}" if scope else ""


def _value_near(points: list[tuple[datetime, float]], when: datetime, slack: timedelta) -> float | None:
    near = [v for t, v in points if abs(t - when) <= slack]
    return sorted(near)[len(near) // 2] if near else None


def check_trends(all_series: list[Series], now: datetime, days: int, pct: float) -> list[Finding]:
    out = []
    for s in all_series:
        if s.metric not in METRICS or len(s.points) < 3:
            continue
        name, min_abs = METRICS[s.metric]
        then = _value_near(s.points, now - timedelta(days=days), timedelta(hours=12))
        cur = _value_near(s.points, now, timedelta(hours=3))
        if then is None or cur is None:
            continue
        rise = cur - then
        if rise < min_abs or (then > 0 and rise / then * 100 < pct):
            continue
        rel = f"{rise / then * 100:.0f}%" if then else "from zero"
        bad = s.metric.startswith(("aci.faults", "aci.nodes", "avi."))
        sev = Severity.major if bad else Severity.warning
        out.append(Finding(f"trend:{s.metric}:{s.scope}", PREFIX + "trend", sev,
                           f"{name.capitalize()} rising{_where(s.scope)}: {then:.0f} -> {cur:.0f} in {days} days",
                           f"Up {rise:.0f} ({rel}) over {days} days. "
                           + ("Something is degrading: look for a common node, tenant or change behind it."
                              if bad else "Growth to plan for: check it is expected (new tenant, migration)."),
                           {"metric": s.metric, "scope": s.scope, "then": then, "now": cur, "days": days}))
    return out


def parse_limits(text: str) -> dict[str, float]:
    out = {}
    for part in text.split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            try:
                out[k.strip()] = float(v.strip())
            except ValueError:
                log.warning("MAMBA_CAPACITY_LIMITS: bad value in %r", part)
    return out


def slope_per_day(points: list[tuple[datetime, float]]) -> float:
    """Least-squares slope, per day."""
    if len(points) < 2:
        return 0.0
    t0 = points[0][0]
    xs = [(t - t0).total_seconds() / 86400 for t, _ in points]
    ys = [v for _, v in points]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return 0.0 if den == 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / den


def check_capacity(all_series: list[Series], limits: dict[str, float], horizon_days: int) -> list[Finding]:
    out = []
    for s in all_series:
        limit = limits.get(s.metric)
        if not limit or not s.points:
            continue
        cur = s.points[-1][1]
        used = cur / limit * 100
        per_day = slope_per_day(s.points[-24 * 14:])
        eta = (limit - cur) / per_day if per_day > 0 and cur < limit else None
        name = METRICS.get(s.metric, (s.metric, 0))[0]
        if cur >= limit:
            sev = Severity.critical
            title = f"{name.capitalize()}{_where(s.scope)} at the limit: {cur:.0f} of {limit:.0f}"
        elif eta is not None and eta <= horizon_days:
            sev = Severity.critical if eta <= 7 else Severity.major
            title = f"{name.capitalize()}{_where(s.scope)} will reach the limit in ~{eta:.0f} days"
        elif used >= 80:
            sev, title = Severity.warning, f"{name.capitalize()}{_where(s.scope)} at {used:.0f}% of the limit"
        else:
            continue
        out.append(Finding(f"capacity:{s.metric}:{s.scope}", PREFIX + "capacity", sev, title,
                           f"Now {cur:.0f} of {limit:.0f} ({used:.0f}%), growing {per_day:+.1f}/day over the last "
                           "two weeks. Plan the expansion, clean-up or a split before it is reached.",
                           {"metric": s.metric, "scope": s.scope, "now": cur, "limit": limit,
                            "per_day": round(per_day, 2), "days_to_limit": round(eta, 1) if eta else None}))
    return out


def check_recurring(events: list[AlertEvent], now: datetime, days: int, count: int) -> list[Finding]:
    since = now - timedelta(days=days)
    by: dict[str, list[AlertEvent]] = defaultdict(list)
    for e in events:
        if _aware(e.at) >= since:
            by[e.fingerprint].append(e)
    out = []
    for fp, evs in by.items():
        if len(evs) < count:
            continue
        evs.sort(key=lambda e: e.at)
        last = evs[-1]
        sev = Severity.major if last.severity in ("critical", "major") else Severity.warning
        out.append(Finding(f"recurring:{fp}", PREFIX + "recurring", sev,
                           f"Keeps coming back: {last.title} ({len(evs)} times in {days} days)",
                           f"{last.source} alert on {last.object_dn or 'the same object'} was raised {len(evs)} times "
                           f"since {since:%d/%m}. A recurring alert usually has one root cause (flapping link, "
                           "marginal optic, a job or a change that repeats): worth a permanent fix rather than "
                           "another clear.",
                           {"fingerprint": fp, "source": last.source, "object": last.object_dn, "times": len(evs),
                            "raised_at": [_aware(e.at).isoformat() for e in evs[-10:]]}))
    return out


def parse_windows(text: str) -> list[tuple[set[int], time, time]]:
    """'Sun-Thu 08:00-18:00, Mon 22:00-02:00' -> [(weekdays, start, end)]; an end before start crosses
    midnight (the window belongs to the day it starts)."""
    out = []
    for part in [p.strip() for p in text.split(",") if p.strip()]:
        m = re.match(r"^([A-Za-z]{3})(?:-([A-Za-z]{3}))?\s+(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$", part)
        if not m:
            log.warning("MAMBA_CHANGE_WINDOWS: cannot read %r", part)
            continue
        a, b = DAYS.index(m.group(1).lower()), DAYS.index((m.group(2) or m.group(1)).lower())
        days = {(a + i) % 7 for i in range(((b - a) % 7) + 1)}
        out.append((days, time(int(m.group(3)), int(m.group(4))), time(int(m.group(5)), int(m.group(6)))))
    return out


def in_window(local: datetime, windows: list[tuple[set[int], time, time]]) -> bool:
    for days, start, end in windows:
        t = local.time()
        if start <= end:
            if local.weekday() in days and start <= t < end:
                return True
        else:  # crosses midnight
            if (local.weekday() in days and t >= start) or ((local.weekday() - 1) % 7 in days and t < end):
                return True
    return False


def check_unplanned_changes(changes: list[dict], windows: list[tuple[set[int], time, time]],
                            tz: str) -> list[Finding]:
    if not windows:
        return []
    z = ZoneInfo(tz)
    outside = []
    for c in changes:
        at = datetime.fromisoformat(str(c.get("created", "")).replace("Z", "+00:00"))
        if not in_window(_aware(at).astimezone(z), windows):
            outside.append({**c, "local": _aware(at).astimezone(z).strftime("%a %d/%m %H:%M")})
    if not outside:
        return []
    users = sorted({c.get("user", "") for c in outside})
    sites = sorted({c.get("site", "") for c in outside if c.get("site")})
    lines = [f"{c['local']} {c.get('user', '')} {c.get('ind', '')} {c.get('affected', '')}" for c in outside[:8]]
    return [Finding("unplanned:last24h", PREFIX + "unplanned_change", Severity.major if len(outside) > 5
                    else Severity.warning,
                    f"{len(outside)} APIC change(s) outside the change windows in the last 24 h"
                    + (f" ({', '.join(sites)})" if sites else ""),
                    "By " + ", ".join(users) + ". Check each has an approved change behind it.\n" + "\n".join(lines),
                    {"count": len(outside), "users": users, "sites": sites,
                     "changes": [{k: c.get(k, "") for k in ("site", "local", "user", "ind", "affected")}
                                 for c in outside[:20]]})]


# ------------------------------------------------------------------ run --- #
async def upsert(session: AsyncSession, findings: list[Finding]) -> dict[str, int]:
    """Upsert insight_* suggestions only (the nightly audit owns the rest)."""
    from dataclasses import asdict

    from app.engine.nightly_audit import _plain

    now = datetime.now(UTC)
    existing = {x.key: x for x in (await session.exec(select(Suggestion))).all() if x.category.startswith(PREFIX)}
    stats = {"new": 0, "updated": 0, "resolved": 0}
    keys = set()
    for f in findings:
        keys.add(f.key)
        row = existing.get(f.key)
        if row is None:
            row = Suggestion(key=f.key, category=f.category, severity=f.severity, title=f.title)
            stats["new"] += 1
        else:
            if row.status == SuggestionStatus.resolved:
                row.status = SuggestionStatus.open
                stats["new"] += 1
            else:
                stats["updated"] += 1
        row.title, row.detail, row.severity = f.title, f.detail, f.severity
        row.evidence, row.updated_at = _plain(asdict(f)["evidence"]), now
        session.add(row)
    for key, row in existing.items():
        if key not in keys and row.status in (SuggestionStatus.open, SuggestionStatus.investigating,
                                              SuggestionStatus.assigned):
            row.status, row.updated_at = SuggestionStatus.resolved, now
            session.add(row)
            stats["resolved"] += 1
    await session.commit()
    return stats


async def run(session: AsyncSession, apic: ApicFabric | None = None, avi: AviClient | None = None,
              now: datetime | None = None, take_sample: bool = True) -> dict[str, Any]:
    s = get_settings()
    now = now or datetime.now(UTC)
    own_apic, own_avi = apic is None, avi is None
    apic = apic or ApicFabric.from_settings()
    if avi is None and "avi" not in {x.strip() for x in s.integrations_disabled.split(",")}:
        avi = AviClient.from_settings()
    changes: list[dict] = []
    r = rec()
    try:
        if take_sample:
            with r.timed("Sample fabric and load-balancer counters", "fault counts, endpoints, EPGs, BDs, "
                         "contracts, inactive nodes, Avi VS down, degraded pools") as st:
                rows = await sample(apic, avi)
                for row in rows:
                    session.add(row)
                await session.commit()
                st["count"] = len(rows)
        if s.change_windows.strip():
            try:
                changes = await apic.audit_log((now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S"))
                r.step("Read APIC changes from the last 24 h", count=len(changes))
            except Exception as exc:
                log.info("insights: APIC audit log unreadable: %s", exc)
                r.step("Read APIC changes from the last 24 h", f"unreadable: {exc}"[:300], ok=False)
        else:
            r.step("Unplanned changes check", "off: set MAMBA_CHANGE_WINDOWS to compare changes with the windows")
    finally:
        if own_apic:
            await apic.aclose()
        if own_avi and avi is not None:
            await avi.aclose()
    keep = now - timedelta(days=s.insight_retention_days)
    await session.exec(delete(MetricSample).where(MetricSample.at < keep))  # type: ignore[arg-type]
    await session.exec(delete(AlertEvent).where(AlertEvent.at < keep))  # type: ignore[arg-type]
    await session.commit()
    from app.engine import attachments

    if gone := await attachments.purge(session):
        r.step("Removed old attached files", f"older than {s.attachment_keep_days} days, in no saved investigation",
               count=gone)
    horizon = now - timedelta(days=max(s.insight_trend_days, 14) + 1)
    samples = (await session.exec(select(MetricSample).where(MetricSample.at >= horizon))).all()
    events = (await session.exec(select(AlertEvent).where(
        AlertEvent.at >= now - timedelta(days=s.insight_recurring_days)))).all()
    ser = series(list(samples))
    r.step("Load history", f"{len(samples)} metric samples, {len(events)} alert events", count=len(samples))
    checks = [
        (f"Recurring alerts ({s.insight_recurring_count}+ times in {s.insight_recurring_days} days)",
         lambda: check_recurring(list(events), now, s.insight_recurring_days, s.insight_recurring_count)),
        (f"Trends (rise over {s.insight_trend_pct:g}% in {s.insight_trend_days} days)",
         lambda: check_trends(ser, now, s.insight_trend_days, s.insight_trend_pct)),
        (f"Capacity (limit reached within {s.insight_capacity_days} days)",
         lambda: check_capacity(ser, parse_limits(s.capacity_limits), s.insight_capacity_days)),
        ("Changes outside the change windows", lambda: check_unplanned_changes(changes, parse_windows(s.change_windows),
                                                                             s.tz)),
    ]
    findings: list[Finding] = []
    for name, fn in checks:
        with r.timed(name) as st:
            got = fn()
            st["count"] = len(got)
        findings += got
    from app.engine.nightly_audit import record_suggestion_findings, suggestion_states

    before = await suggestion_states(session, lambda c: c.startswith(PREFIX))
    stats = await upsert(session, findings)
    await record_suggestion_findings(session, findings, before)
    if stats["new"]:
        await get_bus().publish("insight.new", {"count": stats["new"],
                                                "titles": [f.title for f in findings][:5]})
    return {**stats, "insights": len(findings), "samples": len(samples)}
