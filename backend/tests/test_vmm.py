"""vCenter through the ACI VMM integration: read via APIC (signed GETs, no vCenter credentials, no POST),
joined into VM -> EPG/port group -> host -> leaf, with the VMM problems an L3 engineer looks for."""

import respx

from app import contract, integrations
from app.connectors.aci_apic import ApicFabric, vmm_view
from app.engine.reasoning import active_tools
from tests.test_agent import Script, ask, calls, sse, text


async def _vmm():
    f = ApicFabric.from_settings()
    try:
        return await f.vmm()
    finally:
        await f.aclose()


async def test_vm_to_epg_host_and_leaf():
    v = await _vmm()
    web01 = next(x for x in v["vms"] if x["vm"] == "web01")
    assert web01 == {**web01, "site": "DC1", "ip": "10.10.20.15", "epg": "EPG_APP", "tenant": "PROD",
                     "host": "esxi-01.corp.local", "power": "poweredOn"}
    assert "protpaths-101-102" in web01["leaf_path"]
    esxi1 = next(h for h in v["hosts"] if h["host"] == "esxi-01.corp.local")
    assert esxi1["leaf_neighbours"] == ["vmnic0 -> leaf-101 eth1/5 (LLDP)", "vmnic1 -> leaf-102 eth1/5 (LLDP)"]
    assert {p["epg"] for p in v["port_groups"]} == {"EPG_WEB", "EPG_APP", "EPG_DB"}
    assert v["controllers"][0]["state"] == "online" and v["controllers"][0]["site"] == "DC1"
    assert not [x for x in v["vms"] if x["site"] == "DC2"]  # DC2 has no VMM domain


async def test_vmm_problems_explain_the_down_pool_member():
    probs = "\n".join((await _vmm())["problems"])
    assert "esxi-03.corp.local has no LLDP/CDP leaf neighbour" in probs and "(web02)" in probs
    assert "EPG_LEGACY (PROD) is attached to VMM domain DVS-PROD but no port group" in probs
    assert "VM web02 (10.10.20.16) in EPG_WEB has no leaf path" in probs
    assert "db01" not in probs  # powered off: not a reachability problem


def test_offline_vcenter_is_a_problem():
    raw = {"compCtrlr": [{"dn": "comp/prov-VMware/ctrlr-[D]-vc9", "hostOrIp": "vc9", "operSt": "offline"}]}
    assert "vCenter vc9 is offline" in vmm_view(raw, "DC3")["problems"][0]


@respx.mock
async def test_the_watcher_answers_vm_questions_from_vmm():
    script = Script(sse(calls(("aci_vmm", {"name_contains": "web02"}))),
                    sse(text("web02 runs on esxi-03, which has no leaf neighbour [L1].")))
    r, events = await ask(script, "Which host and leaf is web02 on?")
    offered = {t["function"]["name"] for t in script.bodies[0]["tools"]}
    assert "aci_vmm" in offered
    tool = next(m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool")
    assert "VM web02" in tool and "host=esxi-03.corp.local" in tool and "leaf_path=NONE" in tool
    assert "no LLDP/CDP leaf neighbour" in tool


def test_vmware_is_its_own_sense_and_can_be_turned_off(monkeypatch):
    from app.config import get_settings

    assert any(i.name == "vmware" for i in integrations.all_integrations())
    monkeypatch.setattr(get_settings(), "integrations_disabled", "vmware")
    try:
        assert "aci_vmm" not in {t["function"]["name"] for t in active_tools()}
    finally:
        monkeypatch.setattr(get_settings(), "integrations_disabled", "")


async def test_contract_reports_vmm_counts_only():
    rows = await contract.apic_rows()
    vmm = [r for r in rows if r.check.startswith("VMM")]
    assert vmm and all(r.status == contract.OK for r in vmm)
    dc1 = next(r for r in vmm if "DC1" in r.system)
    assert dc1.count == 7 and "esxi" not in repr(dc1)
