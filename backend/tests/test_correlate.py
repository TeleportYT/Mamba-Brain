"""Alert correlation on the simulator fixtures: shared node/object links alerts, recent APIC changes on
those objects are named as possible triggers, and unrelated alerts stay apart."""

import respx

from app.connectors.aci_apic import ApicFabric
from app.connectors.avi_lb import AviClient
from app.connectors.grafana import GrafanaClient
from app.db import session_scope
from app.engine import critical_triage as triage
from app.engine.correlate import correlate
from app.models import AlertSource
from tests.test_agent import Script, ask, calls, sse, text


async def _ingest_fixtures():
    apic, avi, g = ApicFabric.from_settings(), AviClient.from_settings(), GrafanaClient.from_settings()
    try:
        obs = {AlertSource.aci: await triage.collect_aci(apic), AlertSource.avi: await triage.collect_avi(avi),
               AlertSource.grafana: await triage.collect_grafana(g)}
    finally:
        for c in (apic, avi, g):
            await c.aclose()
    async with session_scope() as s:
        for _ in range(2):  # the flap filter verifies on the second poll
            for src, o in obs.items():
                await triage.ingest(s, src, o, full_snapshot=False)


def _find(incidents, title_part):
    return next(i for i in incidents if any(title_part in a["title"] for a in i.alerts))


async def test_incidents_and_triggers():
    await _ingest_fixtures()
    async with session_scope() as s:
        incidents = await correlate(s)
    uplink = _find(incidents, "F0532")
    assert {a["title"] for a in uplink.alerts} >= {"[DC1] F0532 interface-physical-down", "Uplink down"}
    assert "DC1:node-101" in uplink.anchors and "DC1:node-101:eth1/49" in uplink.anchors
    t = uplink.triggers[0]
    assert t["user"] == "netops-dana" and "100G" in t["change"] and 0 <= t["minutes_before"] <= 5

    bd = _find(incidents, "F1394")
    assert {t["action"] for t in bd.triggers} == {"modification", "deletion"}  # routing on, subnet removed
    psu = _find(incidents, "F1451")
    assert psu.triggers and psu.triggers[0]["object"] == "uni/fabric/psuInstP-default"
    assert len(psu.alerts) == 1 and psu.correlated

    # unrelated alerts stay apart: the payments VS has nothing to do with the DC1 uplink
    pay = _find(incidents, "vs-payments")
    assert not any("F0532" in a["title"] for a in pay.alerts) and not pay.triggers
    bgp = _find(incidents, "BGP session down")
    assert not any("F0532" in a["title"] for a in bgp.alerts)


async def test_incidents_api_and_watcher_tool():
    from fastapi.testclient import TestClient

    from app.main import app

    await _ingest_fixtures()
    with TestClient(app) as c:
        t = c.post("/api/auth/login", json={"username": "engineer", "password": "mamba"}).json()["token"]
        rows = c.get("/api/incidents", headers={"Authorization": f"Bearer {t}"}).json()
    assert rows[0]["correlated"] and any(r["triggers"] for r in rows)

    with respx.mock:
        script = Script(sse(calls(("correlated_incidents", {}))), sse(text("ok")))
        _, _ = await ask(script, "is all this one problem?")
    tool = next(m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool")
    assert "incident 1:" in tool and "possible trigger:" in tool and "netops-dana" in tool
    assert "sharing" in tool


async def test_digest_lists_related_alerts_and_triggers(monkeypatch):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from app.config import get_settings
    from app.engine import digest

    await _ingest_fixtures()
    end = datetime.now(ZoneInfo("Asia/Jerusalem")).replace(second=0, microsecond=0)
    monkeypatch.setattr(get_settings(), "digest_times", f"{end - timedelta(hours=8):%H:%M},{end:%H:%M}")
    async with session_scope() as s:
        r = await digest.run(s, deliver=False)
    assert "התראות קשורות ושינויים שאולי גרמו להן" in r["text"]
    assert "שינוי אפשרי: netops-dana modification uni/infra/hpaths-101_eth1_49" in r["text"]


async def test_api_reads_the_workers_stored_pass_and_never_crawls(monkeypatch):
    """M2 / handoff F14: with a worker alive, /api/incidents, MCP and The Watcher read the stored pass. A changed
    alert set serves the stored pass flagged stale and asks the worker for a new one; nothing crawls live."""
    from app.db import session_scope
    from app.engine import correlate as corr
    from app.jobs import incidents as incidents_job
    from app.models import Alert, AlertSource, AlertState, Severity

    corr.reset_cache()
    async with session_scope() as s:
        result, _ms = await corr.refresh(s)  # what the worker's job does
        snap = await corr.snapshot(s)
        assert snap is not None and not snap["stale"] and len(snap["incidents"]) == len(result)

    async def no_crawl(*a, **k):
        raise AssertionError("the web process must not crawl APIC/Avi")

    nudges = []

    async def nudge():
        nudges.append(1)

    async def alive():
        return True

    monkeypatch.setattr(corr, "correlate", no_crawl)
    monkeypatch.setattr(corr, "_worker_alive", alive)
    monkeypatch.setattr(corr, "_nudge_worker", nudge)
    async with session_scope() as s:
        got, stale = await corr.cached(s)
        assert not stale and [i.anchors for i in got] == [i.anchors for i in result] and not nudges
        a = Alert(fingerprint="m2-new", source=AlertSource.aci, severity=Severity.critical,
                  state=AlertState.verified, title="new fault", object_dn="topology/pod-1/node-999/sys")
        s.add(a)
        await s.commit()
        got, stale = await corr.cached(s)  # alerts changed: stored pass, flagged stale, worker asked
        assert stale and len(got) == len(result) and nudges == [1]
        await s.delete(a)
        await s.commit()
    monkeypatch.undo()
    summary = await incidents_job()
    assert "incident" in summary or "No verified alerts" in summary
    corr.reset_cache()
