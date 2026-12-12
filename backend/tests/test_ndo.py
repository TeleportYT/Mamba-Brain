"""NDO, read-only: which EPGs/BDs NDO templates own (and stretch), which are site-local, not deployed or
orphaned, compared live with every site's APIC."""

import httpx
import respx

from app import contract, selfcheck
from app.config import get_settings
from app.connectors import fixtures, ndo
from app.connectors.readonly import ReadOnlyClient
from app.db import session_scope
from app.engine.reasoning import TOOLS, Reasoner, close_clients
from tests.test_agent import Script, ask, calls, sse, text


async def test_ndo_objects_from_schemas():
    n = ndo.NdoClient.from_settings()  # demo fixtures
    objs = await n.objects()
    await n.aclose()
    epgs = {o.name for o in objs if o.kind == "epg"}
    assert epgs == {"EPG_WEB", "EPG_APP", "EPG_DB", "EPG_PAYMENTS"}
    web = next(o for o in objs if o.name == "EPG_WEB")
    assert web.tenant == "PROD" and web.anp == "AP_SHOP" and web.sites == ["DC1", "DC2"] and web.stretched
    assert {o.kind for o in objs} >= {"epg", "bd", "vrf", "contract"}


def test_compare_classifies_every_object():
    objs = [ndo.NdoObject("epg", "EPG_A", "T1", "S", "tpl", "AP", ["DC1"]),
            ndo.NdoObject("epg", "EPG_GONE", "T1", "S", "tpl", "AP", ["DC1"]),
            ndo.NdoObject("bd", "BD_A", "T1", "S", "tpl", "", ["DC1", "DC2"])]
    apic = {"DC1": {"epg": [{"name": "EPG_A", "dn": "uni/tn-T1/ap-AP/epg-EPG_A"},
                            {"name": "EPG_HAND", "dn": "uni/tn-T1/ap-AP/epg-EPG_HAND"},
                            {"name": "EPG_OLD", "dn": "uni/tn-T1/ap-AP/epg-EPG_OLD", "annotation": "orchestrator:msc"}],
                    "bd": [{"name": "BD_A", "dn": "uni/tn-T1/BD-BD_A"}]},
            "DC2": {"epg": [{"name": "EPG_A", "dn": "uni/tn-T1/ap-AP/epg-EPG_A"}], "bd": []}}
    own = ndo.compare(objs, apic)
    assert {(r["site"], r["name"]) for r in own.managed} == {("DC1", "EPG_A"), ("DC1", "BD_A")}
    assert {(r["site"], r["name"]) for r in own.not_deployed} == {("DC1", "EPG_GONE"), ("DC2", "BD_A")}
    # DC2's EPG_A is not in a template for DC2 (template is DC1-only): site-local there
    assert {(r["site"], r["name"]) for r in own.site_local} == {("DC1", "EPG_HAND"), ("DC2", "EPG_A")}
    assert [(r["site"], r["name"]) for r in own.orphaned] == [("DC1", "EPG_OLD")]
    assert next(r for r in own.managed if r["name"] == "BD_A")["stretched"]


async def test_watcher_tool_on_demo_sites():
    async with session_scope() as s:
        r = Reasoner(s)
        ev = (await r.call_tool("ndo_orchestration", {}))[0]
        only = (await r.call_tool("ndo_orchestration", {"name_contains": "PAYMENTS", "site": "DC2"}))[0]
        await close_clients(r)
    body = ev.body
    assert "Shop/Shop-Stretched -> DC1, DC2" in body
    assert "DC1: EPG PROD/AP_SHOP/EPG_PAYMENTS" in body and "DC2: EPG PROD/AP_SHOP/EPG_PAYMENTS" in body
    assert "BD PROD/BD_APP" in body.split("Orphaned")[1].split("Site-local")[0]
    assert "EPG PROD/AP_OLD/EPG_LEGACY" in body.split("Site-local")[1].split("Managed by NDO:")[0]
    assert "stretched" in body.split("Managed by NDO:")[1]
    assert "DC2: EPG PROD/AP_SHOP/EPG_PAYMENTS" in only.body and "DC1: EPG" not in only.body.split("Not deployed")[1]
    assert any(t["function"]["name"] == "ndo_orchestration" for t in TOOLS)


@respx.mock
async def test_model_can_ask_who_owns_an_object():
    script = Script(sse(calls(("ndo_orchestration", {"name_contains": "EPG_LEGACY"}))),
                    sse(text("**Verdict:** Confirmed. EPG_LEGACY is site-local on both sites [L1].")))
    r, events = await ask(script, "Is EPG_LEGACY managed by NDO?")
    tool_msg = next(m for m in script.bodies[1]["messages"] if m["role"] == "tool")
    assert "Site-local" in tool_msg["content"] and "EPG_LEGACY" in tool_msg["content"]


async def test_api_key_headers_and_get_only(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request)
        return fixtures.ndo_handler(request)

    client = ReadOnlyClient("ndo", "https://ndo.corp", transport=httpx.MockTransport(handler),
                            headers={"X-Nd-Username": "mamba-ro", "X-Nd-Apikey": "k"})
    n = ndo.NdoClient(client)
    await n.objects()
    await n.aclose()
    assert seen and all(r.method == "GET" for r in seen)
    assert all(r.headers["X-Nd-Username"] == "mamba-ro" and r.headers["X-Nd-Apikey"] == "k" for r in seen)


def test_site_map(monkeypatch):
    monkeypatch.setattr(get_settings(), "ndo_site_map", "Site-TLV=DC1, Site-HFA = DC2")
    assert ndo.site_map() == {"site-tlv": "DC1", "site-hfa": "DC2"}


async def test_contract_and_selfcheck_skip_when_not_configured():
    rows = await contract.ndo_rows()
    assert rows[0].system == "ndo" and "not set" in rows[0].note
    status, detail, _ = await selfcheck.check_ndo()
    assert status == selfcheck.SKIP
