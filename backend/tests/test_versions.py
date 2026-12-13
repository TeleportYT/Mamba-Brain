"""Docs for the release that runs live come first, and evidence says when a doc is for another release."""

from pathlib import Path

from app.db import session_scope
from app.engine import versions as v
from app.ingestion.embedder import Hit
from app.ingestion.smb_watcher import SAMPLE_DOCS, LocalSource, MultiSource, PackSource, index_once

PACK = Path(__file__).parent / "fixtures" / "knowledge-pack"


def test_trains_from_free_text_versions():
    assert v.trains("6.1(x)") == {"6.1"}
    assert v.trains("5.x / 6.x") == {"5", "6"}
    assert v.trains("4.x–6.x") == {"4", "5", "6"}
    assert v.trains("3.x–6.x (core MIT & REST API model)") == {"3", "4", "5", "6"}
    assert v.trains("31.1") == {"31.1"} and v.trains("8.0 (Update 3)") == {"8.0"} and v.trains("4.20 (EUS)") == {"4.20"}
    assert v.trains("1.13.x (master)") == {"1.13"}
    assert v.doc_trains({"product": "BGP", "vendor": "IETF", "version": "RFC 4271"}) == set()
    assert v.doc_trains({"product_id": "aci", "versions": "6.0, 6.1", "version": "whatever"}) == {"6.0", "6.1"}


def test_product_of():
    assert v.product_of({"product": "Cisco ACI / APIC", "vendor": "Cisco"}) == "aci"
    assert v.product_of({"product": "Cisco Nexus Dashboard Orchestrator (NDO) for ACI"}) == "ndo"
    assert v.product_of({"product": "VMware Avi Kubernetes Operator (AKO)"}) == "ako"
    assert v.product_of({"product": "AMKO"}) == "amko"
    assert v.product_of({"product": "Avi Load Balancer"}) == "avi"
    assert v.product_of({"product": "VMware vCenter / vSphere"}) == "vsphere"
    assert v.product_of({"product_id": "OpenShift"}) == "openshift"


def test_live_train_and_fit():
    assert v.live_train("6.0(7e)") == "6.0" and v.live_train("22.1.6") == "22.1"
    assert v.live_train("VMware vCenter Server 8.0.2") == "8.0"
    assert v.fits({"5", "6"}, {"6.0"}) is True and v.fits({"6.1"}, {"6.0"}) is False
    assert v.fits(set(), {"6.0"}) is None and v.fits({"6.1"}, set()) is None


async def test_read_live_in_demo_mode():
    live, raw = await v.read_live()
    assert live["aci"] == {"6.0"} and live["avi"] == {"22.1"} and live["vsphere"] == {"8.0"}
    assert any("6.0(7e)" in x for x in raw["aci"]) and any("6.0(3e)" in x for x in raw["aci"])


def test_rerank_moves_other_releases_after_and_tags_fit():
    def hit(i, meta):
        return Hit(i, i, f"p{i}", "", "", meta, 0.5)

    hits = [hit(1, {"product": "Cisco ACI / APIC", "version": "6.1(x)"}),
            hit(2, {"product": "BGP", "vendor": "IETF", "version": "RFC 4271"}),
            hit(3, {"product": "Cisco ACI / APIC", "version": "5.x / 6.x"})]
    out = v.rerank(hits, {"aci": {"6.0"}})
    assert [h.chunk_id for h in out] == [3, 2, 1]  # the two APIC docs trade places; the RFC keeps its slot
    assert out[0].meta["version_fit"] == "matches live" and out[2].meta["version_fit"] == "live APIC runs 6.0"
    assert "version_fit" not in out[1].meta
    assert [h.chunk_id for h in v.rerank(hits, {})] == [1, 2, 3]  # nothing known: order kept


async def test_evidence_names_the_live_release():
    from app.engine.reasoning import Reasoner

    async with session_scope() as s:
        await index_once(s, MultiSource([LocalSource(SAMPLE_DOCS), PackSource(PACK)]))
    try:
        await v.warm()
        async with session_scope() as s:
            r = Reasoner(s)
            ev = await r.add_docs("L3Out BGP peering on border leaves", k=4)
            await r.avi.aclose()
            await r.grafana.aclose()
        l3out = next(e for e in ev if e.source.get("path", "").endswith("03-l3out.md"))
        assert "live APIC runs 6.0" in l3out.title  # the fixture page is for 6.1(x): kept, but flagged
        live = next(e for e in ev if e.title == "Live software versions")
        assert "APIC:" in live.body and "6.0(7e)" in live.body
    finally:
        async with session_scope() as s:
            await index_once(s, LocalSource(SAMPLE_DOCS))
