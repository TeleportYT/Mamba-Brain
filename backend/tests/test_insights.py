"""Proactive L3 insights: recurring alerts, rising trends, capacity projections, unplanned changes."""

from datetime import UTC, datetime, timedelta

from sqlmodel import select

from app.config import get_settings
from app.connectors.aci_apic import ApicFabric
from app.connectors.avi_lb import AviClient
from app.db import session_scope
from app.engine import critical_triage as triage
from app.engine import insights
from app.engine.reasoning import Reasoner, active_tools, close_clients
from app.models import AlertEvent, AlertSource, MetricSample, Severity, Suggestion, SuggestionStatus

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)  # a Thursday


def _series(metric, scope, values, days=7):
    step = timedelta(days=days) / (len(values) - 1)
    return insights.Series(metric, scope, [(NOW - timedelta(days=days) + i * step, float(v))
                                           for i, v in enumerate(values)])


def test_change_windows():
    w = insights.parse_windows("Sun-Thu 08:00-18:00, Mon 22:00-02:00")
    assert insights.in_window(datetime(2026, 12, 10, 9, 0), w)  # Thu 09:00
    assert not insights.in_window(datetime(2026, 12, 11, 9, 0), w)  # Fri
    assert insights.in_window(datetime(2026, 12, 8, 1, 30), w)  # Tue 01:30, inside Mon's night window
    assert not insights.in_window(datetime(2026, 12, 9, 1, 30), w)  # Wed 01:30
    assert insights.parse_windows("whenever") == []


def test_trends():
    rising = _series("aci.endpoints", "DC1", [20000, 22000, 25000, 27000, 30000])
    flat = _series("aci.endpoints", "DC2", [20000, 20100, 19900, 20050, 20000])
    small = _series("aci.faults.critical", "DC1", [1, 1, 2, 2, 2])  # +1: below the minimum absolute rise
    faults = _series("aci.faults.critical", "DC2", [2, 3, 5, 7, 9])
    out = insights.check_trends([rising, flat, small, faults], NOW, 7, 25)
    by = {f.key: f for f in out}
    assert set(by) == {"trend:aci.endpoints:DC1", "trend:aci.faults.critical:DC2"}
    assert "20000 -> 30000" in by["trend:aci.endpoints:DC1"].title and "DC1" in by["trend:aci.endpoints:DC1"].title
    assert by["trend:aci.faults.critical:DC2"].severity == Severity.major
    assert by["trend:aci.endpoints:DC1"].severity == Severity.warning


def test_capacity_projection():
    limits = insights.parse_limits("aci.endpoints=60000, aci.epgs=15000, junk")
    assert limits == {"aci.endpoints": 60000, "aci.epgs": 15000}
    soon = _series("aci.endpoints", "DC1", [48000, 50000, 52000, 54000, 55000])  # ~1000/day -> ~5 days
    full = _series("aci.epgs", "DC1", [14000, 14500, 15000, 15000, 15200])
    high = _series("aci.epgs", "DC2", [12500, 12500, 12500, 12500, 12500])  # 83%, not growing
    fine = _series("aci.endpoints", "DC2", [1000, 1000, 1000, 1000, 1000])
    out = {f.key: f for f in insights.check_capacity([soon, full, high, fine], limits, 30)}
    assert set(out) == {"capacity:aci.endpoints:DC1", "capacity:aci.epgs:DC1", "capacity:aci.epgs:DC2"}
    assert out["capacity:aci.endpoints:DC1"].severity == Severity.critical
    assert 3 <= out["capacity:aci.endpoints:DC1"].evidence["days_to_limit"] <= 8
    assert "at the limit" in out["capacity:aci.epgs:DC1"].title
    assert out["capacity:aci.epgs:DC2"].severity == Severity.warning


def test_recurring():
    ev = [AlertEvent(at=NOW - timedelta(days=d), fingerprint="aci:F0532:eth1/49", source="aci", severity="critical",
                     title="Port down eth1/49", object_dn="topology/pod-1/node-101/sys/phys-[eth1/49]")
          for d in (0.2, 2, 5)]
    ev += [AlertEvent(at=NOW - timedelta(days=d), fingerprint="avi:vs-x", source="avi", severity="major",
                      title="VS down", object_dn="vs-x") for d in (1, 10)]  # second one is outside 7 days
    out = insights.check_recurring(ev, NOW, 7, 3)
    assert [f.key for f in out] == ["recurring:aci:F0532:eth1/49"]
    assert "3 times in 7 days" in out[0].title and out[0].evidence["times"] == 3


def test_unplanned_changes():
    w = insights.parse_windows("Sun-Thu 08:00-18:00")
    changes = [{"created": "2026-12-10T10:00:00+02:00", "user": "admin", "ind": "modification", "affected": "uni/tn-A",
                "site": "DC1"},
               {"created": "2026-12-11T03:10:00+02:00", "user": "night-owl", "ind": "deletion",
                "affected": "uni/tn-PROD/BD-BD_WEB", "site": "DC2"}]
    out = insights.check_unplanned_changes(changes, w, "Asia/Jerusalem")
    assert len(out) == 1 and out[0].evidence["count"] == 1 and out[0].evidence["users"] == ["night-owl"]
    assert "DC2" in out[0].title and "BD_WEB" in out[0].detail
    assert insights.check_unplanned_changes(changes, [], "Asia/Jerusalem") == []


async def test_alert_events_keep_history_beyond_the_flap_window():
    ob = triage.Observation("aci:F9:x", AlertSource.aci, Severity.critical, "Fan failed", object_dn="node-101/fan")
    async with session_scope() as s:
        await triage.ingest(s, AlertSource.aci, [ob])
        await triage.ingest(s, AlertSource.aci, [])  # cleared
        await triage.ingest(s, AlertSource.aci, [ob])  # raised again
        evs = (await s.exec(select(AlertEvent).where(AlertEvent.fingerprint == "aci:F9:x"))).all()
    assert len(evs) == 2 and evs[0].title == "Fan failed"


async def test_sampling_counts_per_site_from_the_simulator():
    apic, avi = ApicFabric.from_settings(), AviClient.from_settings()
    try:
        rows = await insights.sample(apic, avi)
    finally:
        await apic.aclose()
        await avi.aclose()
    metrics = {(r.metric, r.scope) for r in rows}
    assert {m for m, _ in metrics} >= {"aci.epgs", "aci.bds", "aci.faults.critical", "aci.nodes_inactive",
                                       "avi.vs_down"}
    assert len({sc for m, sc in metrics if m == "aci.epgs"}) == len(apic.sites)  # one per site


async def test_run_upserts_insights_and_resolves_them(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "capacity_limits", "aci.epgs=1000")
    async with session_scope() as db:
        # a week of history: EPGs on DC1 growing fast toward a small limit
        for i, v in enumerate([400, 500, 600, 700, 800]):
            db.add(MetricSample(at=NOW - timedelta(days=7) + timedelta(days=1.75 * i), metric="aci.epgs",
                                scope="DC1", value=v))
        await db.commit()
        r = await insights.run(db, now=NOW, take_sample=False)
        assert r["new"] >= 2
        rows = {x.key: x for x in (await db.exec(select(Suggestion))).all() if x.category.startswith("insight_")}
        assert {"trend:aci.epgs:DC1", "capacity:aci.epgs:DC1"} <= set(rows)
        # the nightly audit's upsert never resolves insight rows
        from app.engine.nightly_audit import _upsert

        await _upsert(db, [], None)
        assert (await db.get(Suggestion, rows["trend:aci.epgs:DC1"].id)).status == SuggestionStatus.open
        # The Watcher can read them
        rs = Reasoner(db)
        try:
            ev = await rs.call_tool("proactive_insights", {"kind": "capacity"})
        finally:
            await close_clients(rs)
        assert "limit" in ev[0].body and "trend" not in ev[0].body
        # condition gone: resolved
        monkeypatch.setattr(s, "capacity_limits", "")
        await db.exec(__import__("sqlmodel").delete(MetricSample))
        await db.commit()
        r = await insights.run(db, now=NOW, take_sample=False)
        assert r["resolved"] >= 2
        assert (await db.get(Suggestion, rows["capacity:aci.epgs:DC1"].id)).status == SuggestionStatus.resolved


def test_tool_is_offered():
    assert "proactive_insights" in {t["function"]["name"] for t in active_tools()}
