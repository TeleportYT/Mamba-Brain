"""Production-sized fabric: 10k EPGs, 3k BDs, 2k contracts, 5k faults, 400 leaves.

Proves the APIC client pages (never one giant response), and that chat, triage and the nightly audit
stay fast and bounded on a real-sized fabric."""

import json
import time

from app.connectors import fixtures
from app.connectors.aci_apic import ApicClient, ApicFabric
from app.connectors.readonly import ReadOnlyClient
from app.db import session_scope
from app.engine import critical_triage as triage
from app.engine import nightly_audit as na
from app.engine.reasoning import Reasoner, close_clients


def large_fabric_client(seen: list):
    def handler(request):
        seen.append(request)
        return fixtures.apic_large_handler(request)
    return ApicFabric([ApicClient(ReadOnlyClient("apic", "https://apic-big", transport=fixtures.mock(handler)), "BIG")])


async def test_class_queries_are_paged():
    seen: list = []
    fab = large_fabric_client(seen)
    epgs = await fab.epgs()
    assert len(epgs) == 10_000
    pages = [r for r in seen if r.url.path.endswith("/fvAEPg.json")]
    assert len(pages) == 10  # 1000 per page
    assert all(r.url.params["page-size"] == "1000" and r.url.params["order-by"] == "fvAEPg.dn" for r in pages)
    biggest = max(len(fixtures.apic_large_handler(r).content) for r in pages[:1])
    assert biggest < 1_000_000  # each page stays small


async def test_chat_on_large_fabric_is_fast_and_prompt_bounded():
    fab = large_fabric_client([])
    async with session_scope() as s:
        r = Reasoner(s, apic=fab)
        t = time.perf_counter()
        events = [ev async for ev in r.run("What EPGs do we have and are all leaves healthy?")]
        took = time.perf_counter() - t
        await close_clients(r)
    cites = next(e for e in events if e["type"] == "citations")["citations"]
    inv = next(c for c in cites if c["title"].startswith("APIC tenants, EPGs and BDs"))
    assert "10000 EPG(s)" in inv["body"] and "names omitted" in inv["body"]
    assert len(r._evidence_block()) < 40_000  # stays a reasonable prompt even with 10k EPGs
    assert took < 15, f"chat evidence took {took:.1f}s"


async def test_triage_and_audit_on_large_fabric():
    fab = large_fabric_client([])
    t = time.perf_counter()
    obs = await triage.collect_aci(fab)
    assert len(obs) == 5_000
    async with session_scope() as s:
        from app.models import AlertSource

        stats = await triage.ingest(s, AlertSource.aci, obs)
        assert stats["new"] == len({o.fingerprint for o in obs}) > 4_000
        stats = await triage.ingest(s, AlertSource.aci, obs)  # second poll: nothing new, all verified
        assert stats["new"] == 0
        snap = await na.take_snapshot(fab, __import__("app.connectors.avi_lb", fromlist=["AviClient"]).AviClient
                                      .from_settings())
        findings = na.check_fabric(snap) + na.check_contracts(snap) + na.check_bd_standards(snap)
        findings += await na.check_missing_docs(s, snap)
    took = time.perf_counter() - t
    titles = [f.title for f in findings]
    assert any("is inactive" in x for x in titles) and any("standard is" in x for x in titles)
    assert sum(f.category == "missing_docs" for f in findings) <= 201
    assert len(json.dumps(snap, default=str)) < 20_000_000
    assert took < 60, f"triage + audit took {took:.1f}s"
