from datetime import UTC, datetime, timedelta

from sqlmodel import select

from app.config import get_settings
from app.connectors.aci_apic import ApicClient
from app.connectors.avi_lb import AviClient
from app.db import session_scope
from app.engine import critical_triage as triage
from app.engine import nightly_audit as na
from app.engine.reasoning import Reasoner, close_clients, extract_entities
from app.ingestion.smb_watcher import index_once
from app.models import Alert, AlertSource, AlertState, Severity, Suggestion


def ob(fp, started=None):
    return triage.Observation(fingerprint=fp, source=AlertSource.grafana, severity=Severity.critical,
                              title=fp, started=started)


async def test_flap_filter_needs_two_polls():
    async with session_scope() as s:
        await triage.ingest(s, AlertSource.grafana, [ob("t:new", datetime.now(UTC))])
        a = (await s.exec(select(Alert).where(Alert.fingerprint == "t:new"))).one()
        assert a.state == AlertState.pending
        await triage.ingest(s, AlertSource.grafana, [ob("t:new", datetime.now(UTC))])
        await s.refresh(a)
        assert a.state == AlertState.verified


async def test_old_alert_verified_immediately_and_resolves():
    async with session_scope() as s:
        await triage.ingest(s, AlertSource.aci, [triage.Observation(
            "t:old", AlertSource.aci, Severity.critical, "old", started=datetime.now(UTC) - timedelta(hours=1))])
        a = (await s.exec(select(Alert).where(Alert.fingerprint == "t:old"))).one()
        assert a.state == AlertState.verified
        await triage.ingest(s, AlertSource.aci, [])
        await s.refresh(a)
        assert a.state == AlertState.resolved


async def test_flapping_is_suppressed():
    n = get_settings().flap_max_transitions + 1
    async with session_scope() as s:
        for _ in range(n):
            await triage.ingest(s, AlertSource.avi, [ob("t:flap", datetime.now(UTC))])
            await triage.ingest(s, AlertSource.avi, [])
        await triage.ingest(s, AlertSource.avi, [ob("t:flap", datetime.now(UTC))])
        a = (await s.exec(select(Alert).where(Alert.fingerprint == "t:flap"))).one()
        assert a.state == AlertState.suppressed


async def test_nightly_audit_findings():
    async with session_scope() as s:
        await index_once(s)
        run = await na.run_audit(s, ApicClient.from_settings(), AviClient.from_settings())
        assert run.status == "ok"
        cats = {x.category for x in (await s.exec(select(Suggestion))).all()}
        titles = " ".join(x.title for x in (await s.exec(select(Suggestion))).all())
    assert {"cert_expiry", "single_member_pool", "shadowed_contract", "drift", "missing_docs", "fabric"} <= cats
    assert "pool-payments" in titles and "C_ANY_ANY_OLD" in titles and "EPG_LEGACY" in titles
    assert "vs-shop-web" not in titles.split("No documentation mentions")[-1]  # it has a runbook


def test_entities():
    e = extract_entities("Can I add C_WEB_TO_APP between EPG_WEB and EPG_DB on leaf-101 for 10.10.20.15?")
    assert e["contract"] == ["C_WEB_TO_APP"] and "EPG_DB" in e["epg"] and e["ip"] == ["10.10.20.15"]


async def test_reasoner_pushes_back_in_stub_mode():
    async with session_scope() as s:
        await index_once(s)
        r = Reasoner(s)
        events = [ev async for ev in r.run("Let's remove a member from pool-payments and change vs-payments tonight")]
        await close_clients(r)
    text = "".join(e.get("text", "") for e in events if e["type"] == "token")
    assert "No rollback stated" in text
    assert "No redundancy" in text
    assert events[-1]["type"] == "done"
    steps = [e["step"] for e in events if e["type"] == "trace"]
    assert steps[0] == "plan" and "observe" in steps and "challenge" in steps


async def test_reasoner_hebrew():
    async with session_scope() as s:
        r = Reasoner(s)
        plan = await r.plan("האם מותר לשנות את החוזה C_WEB_TO_APP?")
        await close_clients(r)
    assert plan.language == "Hebrew" and plan.is_change


async def test_fabric_question_gets_inventory_and_pushback():
    async with session_scope() as s:
        r = Reasoner(s)
        events = [ev async for ev in r.run("How many sites/pods does our ACI fabric have, and are all leaves healthy?")]
        await close_clients(r)
    cites = next(e for e in events if e["type"] == "citations")["citations"]
    titles = [c["title"] for c in cites]
    assert "APIC fabric inventory (pods, nodes, versions)" in titles
    inv = next(c for c in cites if c["title"].startswith("APIC fabric inventory"))
    assert "pod-1" in inv["body"] and "pod-2" in inv["body"]
    assert "Inactive fabric node(s)" in titles and "Mixed switch software" in titles


def test_fabric_audit_checks():
    snap = {"nodes": {
        "a": {"dn": "a", "name": "leaf-1", "pod": "1", "role": "leaf", "model": "m", "id": "1", "version": "v2",
              "fabricSt": "active"},
        "b": {"dn": "b", "name": "leaf-2", "pod": "1", "role": "leaf", "model": "m", "id": "2", "version": "v2",
              "fabricSt": "inactive"},
        "c": {"dn": "c", "name": "leaf-3", "pod": "2", "role": "leaf", "model": "m", "id": "3", "version": "v1",
              "fabricSt": "active"}}}
    titles = [f.title for f in na.check_fabric(snap)]
    assert "leaf-2 (pod-1) is inactive" in titles and "leaf-3 runs v1, fabric standard is v2" in titles
