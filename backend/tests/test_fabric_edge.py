"""The fabric edge: where ACI meets firewalls and routers (L3Out, BGP, L4-L7 devices, service graphs, PBR),
read through APIC for any vendor, plus the Palo Alto template's side of the same links."""

import respx

from app import contract, integrations
from app.config import get_settings
from app.connectors.aci_apic import ApicFabric, edge_view
from tests.test_agent import Script, ask, calls, sse, text


async def _edge():
    f = ApicFabric.from_settings()
    try:
        return await f.edge()
    finally:
        await f.aclose()


async def test_l3out_bgp_devices_graphs_pbr():
    e = await _edge()
    o = e["l3outs"][0]
    assert (o["l3out"], o["tenant"], o["vrf"], o["site"]) == ("L3O_FW_EDGE", "PROD", "VRF_PROD", "DC1")
    assert o["paths"] == ["node-201 eth1/48 10.255.10.1/30 vlan-100 (sub-interface)",
                          "node-202 eth1/48 10.255.10.5/30 vlan-100 (sub-interface)"]
    assert {(p["node"], p["peer"], p["state"]) for p in e["bgp_peers"]} == {
        ("node-201", "10.255.10.2", "established"), ("node-202", "10.255.10.6", "idle")}
    assert e["devices"][0]["device"] == "PA-FW-CLUSTER" and e["devices"][0]["type"] == "FW"
    assert e["service_graphs"] == [{"site": "DC1", "graph": "SG_WEB_INSPECT", "contract": "C_WEB_TO_APP",
                                    "state": "applied"}]
    assert e["pbr"][0]["ip"] == "10.255.20.1"
    assert e["problems"] == ["DC1: BGP peer 10.255.10.6 on node-202 (PROD:VRF_PROD) is idle"]


def test_edge_problems():
    raw = {"l3extOut": [{"dn": "uni/tn-T/out-O1", "name": "O1"}],
           "l3extRsPathL3OutAtt": [{"dn": "uni/tn-T/out-O1/lnodep-a/lifp-b/rspathL3OutAtt-[x]",
                                    "tDn": "topology/pod-1/paths-301/pathep-[eth1/1]", "addr": "1.1.1.1/30"}],
           "vnsGraphInst": [{"graphDn": "uni/tn-T/AbsGraph-G", "ctrctDn": "uni/tn-T/brc-C", "configSt": "failed"}]}
    probs = edge_view(raw, "DC9")["problems"]
    assert "DC9: service graph G on contract C is failed" in probs
    assert "DC9: L3Out O1 has a single border-leaf path: no redundancy" in probs


@respx.mock
async def test_the_watcher_follows_the_link_from_fabric_to_firewall(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "integrations_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "integrations_sim", "inproc")
    integrations.reload()
    try:
        script = Script(sse(calls(("aci_fabric_edge", {"name_contains": "FW"}),
                                  ("x_panos_virtual_routers", {}))),
                        sse(text("BGP to the firewall is down on border-leaf-202 [L1]; the firewall still has it "
                                 "configured as peer 10.255.10.5 [L2].")))
        r, events = await ask(script, "Is BGP between the fabric and the Palo Alto healthy on both border leaves?")
        tools = [m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool"]
        assert any("peer 10.255.10.6 ebgp: idle" in t and "L3Out PROD/L3O_FW_EDGE" in t for t in tools)
        assert any("10.255.10.5" in t and "65010" in t for t in tools)
    finally:
        integrations.reload()


async def test_contract_reports_edge_counts_only():
    rows = [r for r in await contract.apic_rows() if r.check.startswith("fabric edge")]
    assert rows and all(r.status == contract.OK for r in rows)
    dc1 = next(r for r in rows if "DC1" in r.system)
    assert dc1.count == 5 and "10.255" not in repr(dc1)


async def test_edge_names_the_border_leaves_and_filters_by_name():
    """APIC gives node ids only; the team asks by switch name ("BGP on border-leaf-201?")."""
    from app.db import session_scope
    from app.engine.reasoning import Reasoner, close_clients

    async with session_scope() as s:
        r = Reasoner(s)
        try:
            [ev] = await r.add_edge(name_contains="border-leaf-201")
        finally:
            await close_clients(r)
    assert "node-201 border-leaf-201 eth1/48" in ev.body
    assert "BGP node-201 border-leaf-201 (DC1, PROD:VRF_PROD) peer 10.255.10.2 ebgp: established" in ev.body
    assert "on node-202 border-leaf-202 (PROD:VRF_PROD) is idle" in ev.body
