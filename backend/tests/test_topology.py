"""The network map: what is found on APIC and in documents, and that the team's word always wins."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlmodel import delete, select

from app.config import get_settings
from app.connectors import fixtures
from app.db import session_scope
from app.engine import topology as T
from app.ingestion import glossary
from app.main import app
from app.models import DocChunk, Document, TopoItem, TopoReading


@pytest.fixture(autouse=True)
def _clean():
    async def wipe():
        async with session_scope() as s:
            for m in (TopoItem, TopoReading, DocChunk, Document):
                await s.exec(delete(m))
            await s.commit()

    asyncio.run(wipe())
    yield
    asyncio.run(wipe())
    glossary.set_team_terms([])


async def learn(title: str, *texts: str, path: str = "", **meta) -> int:
    async with session_scope() as s:
        d = Document(path=path or f"//share/{title}", sha256=title, doc_type="txt", title=title)
        s.add(d)
        await s.flush()
        for i, t in enumerate(texts):
            s.add(DocChunk(document_id=d.id, ordinal=i, text=t, meta=meta))
        await s.commit()
        return d.id


async def look() -> dict:
    async with session_scope() as s:
        return await T.discover(s)


async def get(name: str, kind: str = "", site: str = "") -> TopoItem:
    async with session_scope() as s:
        tree = await T.load(s)
        hits = [x for x in tree.by_id.values() if x.name == name and (not kind or x.kind == kind)
                and (not site or any(u.name == site for u in tree.path(x)))]
        assert len(hits) == 1, [(x.key, x.kind) for x in hits]
        return hits[0]


async def path(x: TopoItem) -> list[str]:
    async with session_scope() as s:
        tree = await T.load(s)
        return [u.name for u in tree.path(tree.by_id[x.id])]


async def change(x: TopoItem, **changes) -> None:
    async with session_scope() as s:
        tree = await T.load(s)
        await T.edit(s, tree, tree.by_id[x.id], changes, "dana")


def claims(text: str, **meta) -> set[tuple]:
    return {(c.kind, c.name, c.site, c.parent) for c in T.extract(text, meta)}


# ------------------------------------------------------------ reading ---- #
def test_table_rows_say_what_sits_where():
    got = claims("Site: Haifa; Tenant: ORION; VRF: pay-vrf; VLAN: 120; Name: Card users; Subnet: 10.20.30.0/24")
    assert got == {("site", "Haifa", "", ""), ("network", "ORION", "Haifa", ""), ("vrf", "pay-vrf", "Haifa", "ORION"),
                   ("subnet", "Card users", "Haifa", "pay-vrf")}
    doc = claims("Location | VRF | Prefix\nHaifa | pay-vrf | 10.20.30.0/24\nEilat | pay-vrf | 10.20.31.0/24")
    assert {("vrf", "pay-vrf", "Haifa", ""), ("vrf", "pay-vrf", "Eilat", ""),
            ("subnet", "10.20.31.0/24", "Eilat", "pay-vrf")} <= doc


def test_device_config():
    got = T.extract("vrf context pay\ninterface Vlan120\n  description CARD_USERS\n  vrf member pay\n"
                    "  ip address 10.20.30.1/24\ninterface Vlan121\n  ip address 10.20.31.1 255.255.255.0\n",
                    {"site": "Haifa"})
    seg = {c.name: c for c in got if c.kind == "subnet"}
    card = seg["CARD_USERS"]
    assert (card.parent, card.subnet, card.vlan) == ("pay", "10.20.30.0/24", "120")
    assert (seg["VLAN 121"].parent, seg["VLAN 121"].subnet) == ("", "10.20.31.0/24")
    assert all(c.site == "Haifa" for c in got if c.kind != "site")


def test_running_text_in_both_languages_without_ordinary_words():
    assert ("vrf", "VRF_PAY", "DC1", "") in claims("Payments run in VRF_PAY VRF at site DC1.")
    assert {("site", "DC2", "", ""), ("network", "ORION-A", "DC2", "")} <= claims("באתר DC2 יש רשת ORION-A")
    assert claims("The VRF is configured per tenant and the network was down. Check the site before each VRF change; "
                  "VRF BGP sessions, network QoS and the management VRF are covered elsewhere.") == set()
    assert claims("VRF vrf-legacy is VRF-aware") == {("vrf", "vrf-legacy", "", "")}
    # two sites on one line: which one the VRF is in stays open
    assert ("vrf", "VRF_PAY", "", "") in claims("VRF_PAY VRF exists in site DC1 and site DC2")


def test_the_model_can_misfile_but_not_invent():
    reply = ('{"items": [{"name": "Payments Core", "kind": "network", "site": "Haifa", "inside": ""},'
             '{"name": "Ghost", "kind": "vrf"}, {"name": "Haifa", "kind": "planet"}]}')
    got = T.model_claims(reply, "The Payments  Core moved to Haifa last year.")
    assert [(c.name, c.kind, c.site) for c in got] == [("Payments Core", "network", "Haifa")]
    assert T.model_claims("sorry", "x") == []


async def test_the_model_reads_each_passage_once(monkeypatch):
    class Llm:
        provider, calls = "x", 0

        async def complete(self, msgs, **_):
            Llm.calls += 1
            return '{"items": [{"name": "Payments Core", "kind": "network"}]}'

    monkeypatch.setattr(T, "get_llm", lambda role="main": Llm())
    did = await learn("notes", "Payments Core is the network of the card systems.", "Lunch is at noon.")
    await look()
    await look()
    assert Llm.calls == 1
    assert (await get("Payments Core")).evidence[0]["how"] == "model"
    async with session_scope() as s:  # forgotten document: what was read in it goes too
        await s.exec(delete(DocChunk).where(DocChunk.document_id == did))
        await s.commit()
    await look()
    async with session_scope() as s:
        assert (await s.exec(select(TopoItem).where(TopoItem.name == "Payments Core"))).first() is None


# ---------------------------------------------------------- discovery ---- #
async def test_apic_becomes_sites_networks_vrfs_and_subnets():
    res = await look()
    assert res["site"] == 2 and not res["unread"]
    bd = await get("BD_WEB", site="DC1")
    assert await path(bd) == ["DC1", "PROD", "VRF_PROD"] and bd.detail["subnets"] == ["10.10.10.1/24"]
    again = await look()
    assert (again["new"], again["gone"], again["items"]) == (0, 0, res["items"])


async def test_documents_support_apic_items_and_add_new_ones():
    await learn("plan", "Site: DC1; VRF: VRF_PROD; Subnet: 10.10.10.0/24\nSite: Haifa; VRF: VRF_PROD; VLAN: 12",
                "VRF_DMZ VRF carries partner traffic")
    await look()
    dc1 = await get("VRF_PROD", site="DC1")
    assert {e["from"] for e in dc1.evidence} == {"apic", "docs"} and dc1.origin == "apic"
    assert (await get("VRF_PROD", site="DC2")).evidence_count == 1  # the document says DC1, so DC2 gets nothing
    assert (await get("VRF_PROD", site="Haifa")).origin == "docs"
    assert [(await get("VRF_DMZ", site=s)).evidence_count for s in ("DC1", "DC2")] == [2, 2]  # no site: both


async def test_reference_material_is_not_this_environment(monkeypatch):
    monkeypatch.setattr(get_settings(), "knowledge_pack_dir", "/pack")
    await learn("guide", "vrf context EXAMPLE_A", path="/pack/cisco/guide.md")
    await look()
    async with session_scope() as s:
        assert "Nothing" in await T.describe(s, "EXAMPLE_A")


async def test_an_unreachable_site_keeps_its_items(monkeypatch):
    before = await look()
    from app.connectors.aci_apic import ApicClient
    real = ApicClient.networks

    async def networks(self):
        if self.site == "DC2":
            raise TimeoutError("no route")
        return await real(self)

    monkeypatch.setattr(ApicClient, "networks", networks)
    res = await look()
    assert (res["unread"], res["gone"], res["items"]) == (["DC2"], 0, before["items"])


# --------------------------------------------------- the team's word ---- #
async def test_reclassify_and_move_survive_the_next_look():
    did = await learn("notes", "network ORION-PAY is at site DC1")
    await look()
    x, prod = await get("ORION-PAY"), await get("PROD", site="DC2")
    assert (x.kind, await path(x)) == ("network", ["DC1"])
    await change(x, kind="vrf", parent_id=prod.id, name="Payments")
    await look()
    x = await get("Payments")
    assert (x.kind, x.state, x.aliases, await path(x)) == ("vrf", "confirmed", ["ORION-PAY"], ["DC2", "PROD"])
    assert x.guess["kind"] == "network" and x.seen
    async with session_scope() as s:
        await s.exec(delete(DocChunk).where(DocChunk.document_id == did))
        await s.commit()
    await look()  # the document is gone, the team's word is not
    x = await get("Payments")
    assert not x.seen and await path(x) == ["DC2", "PROD"]


async def test_ruled_out_does_not_come_back_and_its_contents_move_up():
    await learn("notes", "Site: DC1; Network: BACKUP-OLD; VRF: vrf-bk")
    await look()
    async with session_scope() as s:
        tree = await T.load(s)
        x = next(r for r in tree.by_id.values() if r.name == "BACKUP-OLD")
        await T.bulk(s, tree, {x.id}, "reject", "dana")
    assert await path(await get("vrf-bk")) == ["DC1"]
    await look()
    assert (await get("BACKUP-OLD")).state == "rejected" and await path(await get("vrf-bk")) == ["DC1"]
    async with session_scope() as s:
        assert "NOT a network" in await T.describe(s, "backup-old")
        await T.bulk(s, await T.load(s), {x.id}, "restore", "dana")
    assert await path(await get("vrf-bk")) == ["DC1", "BACKUP-OLD"]


async def test_merged_site_takes_its_contents_now_and_later():
    await learn("a", "Site: DC-1; VRF: vrf-lab")
    await look()
    async with session_scope() as s:
        tree = await T.load(s)
        by = {x.name: x for x in tree.by_id.values() if x.kind == "site"}
        await T.merge(s, tree, by["DC-1"], by["DC1"], "dana")
    assert await path(await get("vrf-lab")) == ["DC1"]
    await learn("b", "Site: DC-1; VRF: vrf-lab2\nSite: DC-1; VRF: VRF_PROD")
    await look()
    assert await path(await get("vrf-lab")) == ["DC1"] and await path(await get("vrf-lab2")) == ["DC1"]
    assert (await get("VRF_PROD", site="DC1")).evidence_count == 2


async def test_networks_inside_a_vrf_or_around_it():
    await learn("a", "Site: DC1; Network: ORION; VRF: pay-vrf")
    await look()
    async with session_scope() as s:
        tree = await T.load(s)
        by = {x.name: x for x in tree.by_id.values()}
        await T.edit(s, tree, by["pay-vrf"], {"parent_id": by["DC1"].id}, "dana")
        await T.edit(s, tree, by["ORION"], {"parent_id": by["pay-vrf"].id}, "dana")
    await look()
    assert await path(await get("ORION")) == ["DC1", "pay-vrf"] and await path(await get("pay-vrf")) == ["DC1"]


async def test_what_holds_a_confirmed_item_stays():
    did = await learn("notes", "Site: Haifa; Network: ORION; VRF: pay-vrf")
    await look()
    await change(await get("pay-vrf"), note="cards")
    async with session_scope() as s:
        await s.exec(delete(DocChunk).where(DocChunk.document_id == did))
        await s.commit()
    await look()
    assert await path(await get("pay-vrf")) == ["Haifa", "ORION"]


async def test_confirmed_names_reach_the_glossary_prompt_and_answers():
    await learn("notes", "network ORION-PAY is at site DC1", "network Users-lan is at site DC1")
    await look()
    async with session_scope() as s:
        assert await T.prompt_line(s) == ""
    await change(await get("ORION-PAY"), kind="vrf", aliases=["cards vrf"], note="Card processing")
    t = glossary.get().find("why is the cards vrf slow?")[0]
    assert t.line() == "ORION-PAY (also cards vrf): other, VRF in site DC1. Card processing"
    await change(await get("DC1", "site"), note="")
    from app.engine.reasoning import Reasoner, close_clients

    async with session_scope() as s:
        assert "sites DC1" in await T.prompt_line(s)
        r = Reasoner(s)
        ev = await r.call_tool("network_map", {"name": "cards vrf"})
        await close_clients(r)
    assert "ORION-PAY: VRF in site DC1" in ev[0].body and "confirmed by dana" in ev[0].body


async def test_an_ip_finds_its_subnet():
    await look()
    async with session_scope() as s:
        out = await T.describe(s, "10.10.10.77")
    assert "BD_WEB: subnet in VRF VRF_PROD, network PROD, site DC1" in out and "BD_APP" not in out


async def test_large_fabrics(monkeypatch):
    import time

    from app.connectors.aci_apic import ApicClient
    from app.connectors.readonly import ReadOnlyClient
    monkeypatch.setattr(ApicClient, "for_site", classmethod(lambda cls, n, u: cls(ReadOnlyClient(
        "apic", u, transport=fixtures.mock(fixtures.apic_large_handler_for(n))), n)))
    res = await look()
    assert res["subnet"] == 6000 and res["vrf"] == 150
    t0 = time.monotonic()
    async with session_scope() as s:
        assert len((await T.describe(s)).splitlines()) <= 41
    assert time.monotonic() - t0 < 5


# --------------------------------------------------------------- API ---- #
def test_api_roles_and_edits():
    asyncio.run(learn("notes", "network ORION-PAY is at site DC1"))
    asyncio.run(look())
    with TestClient(app) as c:
        def hdr(u):
            return {"Authorization": f"Bearer {c.post('/api/auth/login', json={'username': u, 'password': 'mamba'}).json()['token']}"}  # noqa: E501

        adm, eng = hdr("admin"), hdr("dana")
        o = c.get("/api/topology", headers=eng).json()
        assert o["can_edit"] is False and o["counts"]["site"] == 2 and all(i["kind"] != "subnet" for i in o["items"])
        by = {i["name"]: i for i in o["items"] if not i["path"] or i["path"][0]["name"] == "DC1"}
        vrf, pay = by["VRF_PROD"], by["ORION-PAY"]
        assert vrf["inside"] == 2
        subs = c.get(f"/api/topology/items?parent={vrf['id']}", headers=eng).json()
        assert [i["name"] for i in subs["items"]] == ["BD_APP", "BD_WEB"]
        assert c.patch(f"/api/topology/{pay['id']}", headers=eng, json={"kind": "vrf"}).status_code == 403
        r = c.patch(f"/api/topology/{pay['id']}", headers=adm, json={"kind": "site", "parent_id": vrf["id"]})
        assert r.status_code == 422 and "can't sit inside" in r.json()["detail"]
        r = c.patch(f"/api/topology/{by['PROD']['id']}", headers=adm, json={"parent_id": vrf["id"]})
        assert r.status_code == 422 and "move it out first" in r.json()["detail"]
        r = c.patch(f"/api/topology/{pay['id']}", headers=adm, json={"kind": "vrf", "parent_id": by["PROD"]["id"]})
        assert [p["name"] for p in r.json()["path"]] == ["DC1", "PROD"] and r.json()["guess"]["kind"] == "network"
        r = c.post(f"/api/topology/{pay['id']}/reset", headers=adm).json()
        assert (r["kind"], r["state"], [p["name"] for p in r["path"]]) == ("network", "guess", ["DC1"])
        assert c.post("/api/topology/bulk", headers=adm, json={"ids": [by["PROD"]["id"]], "action": "confirm",
                                                               "inside": True}).json() == {"changed": 4}
        assert c.delete(f"/api/topology/{pay['id']}", headers=adm).status_code == 422
        new = c.post("/api/topology", headers=adm, json={"kind": "site", "name": "Eilat"}).json()
        assert c.post("/api/topology", headers=adm, json={"kind": "site", "name": "eilat"}).status_code == 422
        assert c.delete(f"/api/topology/{new['id']}", headers=adm).json() == {"ok": True}
        r = c.post("/api/topology/bulk", headers=adm, json={"ids": [pay["id"]], "action": "reject"})
        assert r.json()["changed"] == 1
        out = c.get("/api/topology/items?state=rejected", headers=eng).json()
        assert [i["name"] for i in out["items"]] == ["ORION-PAY"]
        assert c.get("/api/topology", headers=eng).json()["ruled_out"] == 1
