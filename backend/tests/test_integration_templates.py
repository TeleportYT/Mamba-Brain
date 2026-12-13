"""Ready-made integration templates: every one parses, and every endpoint answers against the simulator's
synthetic data, through the same GET-only client and contract test used on-prem."""

import httpx
import pytest
import respx

from app import contract, integrations
from app.config import get_settings
from app.engine.reasoning import active_tools
from app.integrations import rest
from app.sim import integrations as sim_x
from tests.test_agent import Script, ask, calls, sse, text

EXPECTED = {"netbox", "f5", "panos", "fortigate", "infoblox", "ise", "prometheus", "servicenow", "k8s"}
SAMPLE_ARGS = {"pool": "~Common~web_pool", "id": "1", "ip": "10.10.20.15", "query": "up == 0",
               "name_contains": "e", "mac": "00:50:56:AA:BB:01", "text": "optic"}


@pytest.fixture
def sim(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "integrations_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "integrations_sim", "inproc")
    integrations.reload()
    yield
    integrations.reload()


def test_every_template_is_valid_and_has_unique_tools():
    specs = rest.load_templates()
    assert {s.name for s in specs} == EXPECTED
    names = [t["function"]["name"] for s in specs for t in s.tools()]
    assert len(names) == len(set(names))
    for s in specs:
        assert s.auth.get("type") in ("none", "bearer", "header", "basic")
        if s.auth.get("type") != "none":
            assert s.auth.get("secret")  # credentials always come from OpenBao
        for ep in s.endpoints:
            assert ep.fields or ep.max_items <= 5, f"{s.name}.{ep.name}: list endpoints must declare fields"


async def test_every_endpoint_answers_from_the_simulator(sim):
    specs = integrations.rest_specs()[0]
    assert {s.name for s in specs} == EXPECTED
    for spec in specs:
        c = rest.client_for(spec)
        try:
            for ep in spec.endpoints:
                args = {p.name: SAMPLE_ARGS.get(p.name, "a") for p in ep.params if p.required}
                total, rows = await rest.query(c, ep, args)
                assert total >= 1 and rows, f"{spec.name}.{ep.name} returned nothing"
                if ep.fields:
                    assert set(rows[0]) == set(ep.fields)
                    assert any(v for v in rows[0].values()), f"{spec.name}.{ep.name}: every field empty"
        finally:
            await c.aclose()


def test_param_alias_and_format():
    spec = next(s for s in rest.load_templates() if s.name == "ise")
    ep = next(e for e in spec.endpoints if e.name == "network_devices")
    assert rest.build_request(ep, {"name_contains": "leaf"}) == (
        "/ers/config/networkdevice", {"size": 100, "filter": "name.CONTAINS.leaf"})
    ib = next(s for s in rest.load_templates() if s.name == "infoblox")
    a = next(e for e in ib.endpoints if e.name == "a_records")
    assert rest.build_request(a, {"name_contains": "shop"})[1] == {"name~": "shop"}
    with pytest.raises(rest.SpecError, match="query:"):
        rest.parse({"name": "x", "base_url": "https://x", "endpoints": [
            {"name": "e", "description": "d", "path": "/e", "params": {"name~": {}}}]}, "f")


def test_list_of_names_is_flattened():
    assert rest._cell([{"name": "port1"}, {"name": "port2"}]) == "port1, port2"
    assert rest._cell(["a", "b"]) == "a, b"


async def test_filters_work_in_the_simulator(sim):
    spec = next(s for s in integrations.rest_specs()[0] if s.name == "servicenow")
    c = rest.client_for(spec)
    try:
        ep = next(e for e in spec.endpoints if e.name == "changes")
        total, rows = await rest.query(c, ep, {"text": "optic"})
    finally:
        await c.aclose()
    assert total == 1 and rows[0]["number"] == "CHG0004398"


async def test_contract_covers_every_template_with_counts_only(sim):
    rows = await contract.rest_rows()
    systems = {r.system for r in rows}
    assert {f"x_{n}" for n in EXPECTED} <= systems
    assert not [r for r in rows if r.status == "FAIL"], [r for r in rows if r.status == "FAIL"]
    dump = str([r.__dict__ for r in rows])
    assert "10.10." not in dump and "leaf-101" not in dump


def test_sim_refuses_writes():
    r = sim_x.handler(httpx.Request("POST", "https://sim.inproc/f5/mgmt/tm/ltm/virtual", json={}))
    assert r.status_code == 405


def test_a_real_file_wins_over_the_sim_template(sim, tmp_path):
    (tmp_path / "f5.yaml").write_text("name: f5\ntitle: My F5\nbase_url: https://f5.corp\nendpoints:\n"
                                      "  - {name: v, description: d, path: /mgmt/tm/ltm/virtual}\n")
    integrations.reload()
    f5 = [s for s in integrations.rest_specs()[0] if s.name == "f5"]
    assert len(f5) == 1 and f5[0].title == "My F5"


@respx.mock
async def test_the_watcher_crosses_systems(sim):
    """An L3 question that spans the fabric, the LB and the ITSM: the model can reach all of them."""
    script = Script(sse(calls(("x_f5_pool_members", {"pool": "~Common~web_pool"}),
                              ("x_servicenow_changes", {"text": "optic"}))),
                    sse(text("web_pool has 1 of 2 members up [L1]; CHG0004398 replaces an optic tonight [L2].")))
    r, events = await ask(script, "Why is the shop pool degraded, and is anyone already on it?")
    offered = {t["function"]["name"] for t in script.bodies[0]["tools"]}
    assert {"x_f5_pool_members", "x_servicenow_changes", "aci_faults"} <= offered
    tool_msgs = [m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool"]
    assert any("10.10.20.16:443" in t and "down" in t for t in tool_msgs)
    assert any("CHG0004398" in t for t in tool_msgs)
    assert "x_k8s_nodes" in {t["function"]["name"] for t in active_tools()}


def test_sim_f5_answers_members_for_every_pool():
    """The model reads pool members for any pool it sees: a pool without a members endpoint looked broken."""
    from app.sim.integrations import F5

    for p in F5["/mgmt/tm/ltm/pool"]["items"]:
        assert f"/mgmt/tm/ltm/pool/~{p['partition']}~{p['name']}/members" in F5, p["name"]
