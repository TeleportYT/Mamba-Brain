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
    # demo mode models two ACI sites, each its own APIC cluster
    assert "APIC fabric inventory - site DC1 (pods, nodes, versions)" in titles
    assert "APIC fabric inventory - site DC2 (pods, nodes, versions)" in titles
    dc1 = next(c for c in cites if c["title"].startswith("APIC fabric inventory - site DC1"))
    assert "pod-1" in dc1["body"] and "pod-2" in dc1["body"]
    assert "Inactive fabric node(s) at site DC1" in titles and "Mixed switch software at site DC1" in titles
    assert "ACI sites run different releases" in titles
    assert not any(t.endswith("at site DC2") for t in titles)  # DC2 is consistent


async def test_unreachable_site_is_reported_not_hidden():
    import httpx

    from app.connectors import fixtures
    from app.connectors.aci_apic import ApicClient, ApicFabric
    from app.connectors.readonly import ReadOnlyClient

    def down(request):
        raise httpx.ConnectError("no route to host", request=request)

    ok = ReadOnlyClient("apic", "https://a", transport=fixtures.mock(fixtures.apic_handler))
    bad = ReadOnlyClient("apic", "https://b", transport=httpx.MockTransport(down))
    fab = ApicFabric([ApicClient(ok, "DC1"), ApicClient(bad, "DC2")])
    nodes = await fab.fabric_nodes()
    assert nodes and {n["site"] for n in nodes} == {"DC1"}
    assert "DC2" in fab.errors and "no route" in fab.errors["DC2"]
    async with session_scope() as s:
        r = Reasoner(s, apic=fab)
        events = [ev async for ev in r.run("Are all ACI sites healthy?")]
        await close_clients(r)
    titles = [c["title"] for c in next(e for e in events if e["type"] == "citations")["citations"]]
    assert "Site DC2 not checked" in titles


def test_multi_site_audit():
    def n(site, dn, name, role, version, st="active"):
        return {"site": site, "dn": dn, "name": name, "pod": "1", "role": role, "model": "m", "id": dn,
                "version": version, "fabricSt": st}
    snap = {"apic_errors": {"DC3": "ConnectError: timeout"}, "nodes": {
        "DC1:a": n("DC1", "a", "leaf-1", "leaf", "v2"), "DC1:c": n("DC1", "c", "apic1", "controller", "6.0"),
        "DC2:a": n("DC2", "a", "leaf-1", "leaf", "v1"), "DC2:c": n("DC2", "c", "apic1", "controller", "5.2")}}
    fs = na.check_fabric(snap)
    titles = [f.title for f in fs]
    assert "ACI sites run different software releases" in titles
    assert "APIC site DC3 could not be audited" in titles
    assert not any("standard is" in t for t in titles)  # each site is internally consistent
    # the same contract on both sites is a stretched copy, not a shadowed duplicate
    c = {"name": "C1", "tenant": "PROD", "filters": ["F"], "providers": ["p"], "consumers": ["c"]}
    contracts = {"DC1:x": {**c, "site": "DC1"}, "DC2:x": {**c, "site": "DC2"}}
    assert not [f for f in na.check_contracts({"contracts": contracts}) if f.category == "shadowed_contract"]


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


async def test_small_talk_skips_checks_and_planning():
    from app.engine.reasoning import SMALL_TALK

    for q in ("Hi", "hello mamba!", "שלום", "תודה רבה", "thanks"):
        assert SMALL_TALK.match(q), q
    for q in ("Hi, is leaf-102 down?", "What is the status of our ACI sites?"):
        assert not SMALL_TALK.match(q), q
    async with session_scope() as s:
        r = Reasoner(s)
        called = []
        orig = r.llm.complete

        async def spy(*a, **k):
            called.append(1)
            return await orig(*a, **k)
        r.llm.complete = spy  # type: ignore[method-assign]
        events = [ev async for ev in r.run("Hi")]
        await close_clients(r)
    assert not called  # no planning call
    assert next(e for e in events if e["type"] == "citations")["citations"] == []
    assert any(e["type"] == "token" for e in events) and events[-1]["type"] == "done"


async def test_slow_model_gets_progress_heartbeat(monkeypatch):
    import asyncio

    import app.engine.reasoning as rz

    async with session_scope() as s:
        r = Reasoner(s)

        async def slow(msgs, max_tokens=None):
            yield "thinking", ""
            await asyncio.sleep(0.25)
            yield "content", "done"
        r.llm.stream_events = slow  # type: ignore[method-assign]
        real_wait_for = asyncio.wait_for
        monkeypatch.setattr(rz.asyncio, "wait_for",
                            lambda aw, timeout: real_wait_for(aw, 0.1 if timeout == 8 else timeout))
        events = [ev async for ev in r._answer([])]
        await close_clients(r)
    details = [e.get("detail", "") for e in events if e["type"] == "trace"]
    assert any(d.startswith("Model is reasoning") for d in details)
    assert any(d.startswith("Still thinking") for d in details)
    assert [e["text"] for e in events if e["type"] == "token"] == ["done"]


async def test_epg_inventory_question_lists_epgs_per_site():
    async with session_scope() as s:
        r = Reasoner(s)
        events = [ev async for ev in r.run("what sites we have? and what EPGs we have?")]
        await close_clients(r)
    cites = next(e for e in events if e["type"] == "citations")["citations"]
    inv = {c["title"]: c["body"] for c in cites if c["title"].startswith("APIC tenants, EPGs and BDs")}
    assert set(inv) == {"APIC tenants, EPGs and BDs - site DC1", "APIC tenants, EPGs and BDs - site DC2"}
    body = inv["APIC tenants, EPGs and BDs - site DC1"]
    assert "tenant PROD" in body and "EPG_WEB" in body and "EPG_DB (isolated)" in body and "BD_APP" in body
    assert any(t.startswith("APIC fabric inventory - site DC2") for t in (c["title"] for c in cites))
    # whole evidence stays prompt-sized
    assert len(r._evidence_block()) < 20000


async def test_mcp_epg_tool():
    from app.mcp.server import get_aci_epgs_and_bds

    fn = getattr(get_aci_epgs_and_bds, "fn", get_aci_epgs_and_bds)
    rows = await fn(tenant="PROD", site="DC2")
    assert rows and all(r["site"] == "DC2" and r["tenant"] == "PROD" for r in rows)
    assert {r["type"] for r in rows} == {"epg", "bd"}
