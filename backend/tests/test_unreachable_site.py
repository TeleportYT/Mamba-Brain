"""A site that can't be read must not make its alerts and findings look cleared.

Before: an unreachable APIC (or one of several) made the poll return no faults for it, and the full-snapshot
ingest resolved every one of its alerts, recorded them as cleared incidents and showed a green Critical panel.
The nightly audit did the same to its findings and reported every BD/contract of that site as "removed".
"""

from datetime import UTC, datetime, timedelta

from sqlmodel import select

from app.db import session_scope
from app.engine import critical_triage as triage
from app.engine import nightly_audit as na
from app.models import Alert, AlertSource, AlertState, PastIncident, Severity, Suggestion, SuggestionStatus


def _ob(fp: str) -> triage.Observation:
    return triage.Observation(fp, AlertSource.aci, Severity.critical, fp,
                              started=datetime.now(UTC) - timedelta(hours=1))


async def test_alerts_of_an_unreachable_site_stay_open():
    async with session_scope() as s:
        await triage.ingest(s, AlertSource.aci, [_ob("aci:DC1:uni/a"), _ob("aci:DC2:uni/b")])
        # DC2 did not answer this poll; DC1 answered and its fault is gone
        unread = triage.unread_sites("aci:", {"DC2": "ConnectTimeout"}, multi=True)
        stats = await triage.ingest(s, AlertSource.aci, [], unread=unread)
        rows = {a.fingerprint: a.state for a in (await s.exec(select(Alert))).all()}
        past = [p.fingerprint for p in (await s.exec(select(PastIncident))).all()]
    assert rows["aci:DC1:uni/a"] == AlertState.resolved
    assert rows["aci:DC2:uni/b"] == AlertState.verified
    assert stats["unconfirmed"] == 1 and stats["resolved"] == 1
    assert "aci:DC2:uni/b" not in past


async def test_single_site_failure_keeps_everything():
    async with session_scope() as s:
        await triage.ingest(s, AlertSource.aci, [_ob("aci:uni/x")])
        await triage.ingest(s, AlertSource.aci, [], unread=triage.unread_sites("aci:", {"main": "403"}, multi=False))
        a = (await s.exec(select(Alert).where(Alert.fingerprint == "aci:uni/x"))).one()
    assert a.state == AlertState.verified


def test_unread_sites_does_not_match_a_longer_site_name():
    unread = triage.unread_sites("aci:", {"DC1": "down"}, multi=True)
    assert unread("aci:DC1:uni/a") and not unread("aci:DC10:uni/a")
    assert triage.unread_sites("aci:", {}, multi=True) is None


async def test_aci_poll_with_apic_down_does_not_clear(monkeypatch):
    """The real job (two simulated APIC sites), with every APIC read failing."""
    from app import jobs
    from app.connectors.aci_apic import ApicClient

    async with session_scope() as s:
        await triage.ingest(s, AlertSource.aci, [_ob("aci:DC1:uni/tn-x/fault-F0001")])

    async def boom(self, severities=("critical", "major")):
        raise ConnectionError("APIC unreachable")

    monkeypatch.setattr(ApicClient, "faults", boom)
    summary = await jobs.aci_critical()
    async with session_scope() as s:
        a = (await s.exec(select(Alert).where(Alert.fingerprint == "aci:DC1:uni/tn-x/fault-F0001"))).one()
    assert a.state == AlertState.verified
    assert "unreachable" in summary.lower()


def _snap(sites, errors=None, bds=(), avi_errors=None, pools=()):
    return {"taken_at": "2026-12-15T02:00:00", "apic_sites": sites, "apic_errors": errors or {},
            "avi_errors": avi_errors or {}, "bds": {k: {"site": k.split(":")[0]} for k in bds},
            "contracts": {}, "pools": {p: {"name": p} for p in pools}}


def test_drift_ignores_an_unreachable_site():
    prev = _snap(["DC1", "DC2"], bds=["DC1:uni/bd-a", "DC2:uni/bd-b"], pools=["p1"])
    now = _snap(["DC1", "DC2"], errors={"DC2": "timeout"}, bds=["DC1:uni/bd-a", "DC1:uni/bd-new"],
                avi_errors={"main": "401"})
    titles = [f.key for f in na.check_drift(prev, now)]
    assert any("DC1:uni/bd-new" in k for k in titles)     # a real change on a site that answered
    assert not any("DC2:uni/bd-b" in k for k in titles)   # not "removed": DC2 was not read
    assert not any(":pools:" in k for k in titles)        # Avi failed: no pool drift either


async def test_findings_stay_open_when_a_site_was_not_read():
    async with session_scope() as s:
        s.add(Suggestion(key="k1", category="fabric", severity=Severity.major, title="t",
                         status=SuggestionStatus.assigned, assigned_to="dana"))
        await s.commit()
        await na._upsert(s, [], None, resolve_missing=False)
        row = (await s.exec(select(Suggestion).where(Suggestion.key == "k1"))).one()
        assert row.status == SuggestionStatus.assigned
        await na._upsert(s, [], None)
        await s.refresh(row)
        assert row.status == SuggestionStatus.resolved
