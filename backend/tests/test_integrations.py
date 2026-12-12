"""Pluggable integrations: built-ins can be turned off, and any REST system is added with a YAML file only."""

from pathlib import Path

import httpx
import pytest
import respx
import yaml

from app import contract, integrations
from app.config import get_settings
from app.engine.reasoning import Reasoner, active_tools, close_clients
from app.integrations import rest
from tests.test_agent import Script, ask, calls, sse, text

EXAMPLES = Path(__file__).resolve().parents[1] / "app" / "integrations" / "templates"

NETBOX = {
    "name": "netbox", "title": "NetBox", "description": "Source of truth for devices.",
    "base_url": "http://netbox.test",
    "endpoints": [
        {"name": "devices", "description": "Devices by name or site.", "path": "/api/dcim/devices/",
         "params": {"q": {"description": "search"}, "site": {"description": "site slug"}},
         "fixed_params": {"limit": 500}, "items": "results",
         "fields": ["name", "site.name", "primary_ip.address"], "max_items": 3, "contract_params": {"limit": 1}},
        {"name": "device", "description": "One device by id.", "path": "/api/dcim/devices/{id}/",
         "params": {"id": {"description": "id", "in_path": True}}},
    ]}

DEVICES = {"count": 5, "results": [
    {"id": i, "name": f"leaf-10{i}", "site": {"name": "DC1"}, "primary_ip": {"address": f"10.0.0.{i}/32"},
     "secret_field": "never shown"} for i in range(1, 6)]}


@pytest.fixture
def netbox_dir(tmp_path, monkeypatch):
    (tmp_path / "netbox.yaml").write_text(yaml.safe_dump(NETBOX))
    monkeypatch.setattr(get_settings(), "integrations_dir", str(tmp_path))
    integrations.reload()
    yield tmp_path
    integrations.reload()


def test_shipped_examples_are_valid():
    files = sorted(EXAMPLES.glob("*.yaml.example"))
    assert files
    for f in files:
        spec = rest.parse(yaml.safe_load(f.read_text()), f.name)
        assert spec.endpoints and all(t["function"]["name"].startswith(f"x_{spec.name}_") for t in spec.tools())


@pytest.mark.parametrize("bad, why", [
    ({**NETBOX, "name": "Net Box"}, "lowercase"),
    ({**NETBOX, "base_url": "netbox.test"}, "https://"),
    ({**NETBOX, "auth": {"type": "basic"}}, "auth.secret"),
    ({**NETBOX, "auth": {"type": "oauth-dance", "secret": "x"}}, "auth.type"),
    ({**NETBOX, "endpoints": [{"name": "a", "description": "d", "path": "https://evil.test/x"}]}, "relative"),
    ({**NETBOX, "endpoints": [{"name": "a", "description": "d", "path": "/x/{id}"}]}, "in_path"),
    ({**NETBOX, "endpoints": [{"name": "a", "description": "d", "path": "/x"}] * 2}, "unique"),
])
def test_invalid_files_are_rejected_with_a_reason(bad, why):
    with pytest.raises(rest.SpecError, match=why):
        rest.parse(bad, "f.yaml")


def test_a_broken_file_is_skipped_not_fatal(netbox_dir):
    (netbox_dir / "broken.yaml").write_text("name: Bad Name\nbase_url: x\nendpoints: []\n")
    integrations.reload()
    st = integrations.status()
    assert "netbox" in [i["name"] for i in st["integrations"]]
    assert len(st["config_errors"]) == 1 and st["config_errors"][0].startswith("broken.yaml")


def test_tools_and_prompt_follow_what_is_enabled(netbox_dir, monkeypatch):
    names = {t["function"]["name"] for t in active_tools()}
    assert {"x_netbox_devices", "x_netbox_device", "avi_pools", "aci_faults", "search_team_docs"} <= names
    assert "NetBox" in integrations.describe() and "Avi" in integrations.describe()
    monkeypatch.setattr(get_settings(), "integrations_disabled", "avi,grafana,netbox")
    names = {t["function"]["name"] for t in active_tools()}
    assert not {n for n in names if n.startswith(("avi_", "grafana_", "x_netbox"))}
    assert "aci_faults" in names and "search_team_docs" in names
    assert "Avi" not in integrations.describe() and "NetBox" not in integrations.describe()


@respx.mock
async def test_rest_tool_reads_only_declared_params_and_fields(netbox_dir):
    route = respx.get("http://netbox.test/api/dcim/devices/").mock(return_value=httpx.Response(200, json=DEVICES))
    from app.db import session_scope

    async with session_scope() as s:
        r = Reasoner(s)
        try:
            ev = await r.call_tool("x_netbox_devices", {"q": "leaf", "bogus": "drop me"})
        finally:
            await close_clients(r)
    req = route.calls.last.request
    assert req.method == "GET" and req.url.params["q"] == "leaf" and req.url.params["limit"] == "500"
    assert "bogus" not in req.url.params
    body = ev[0].body
    assert "name=leaf-101; site.name=DC1; primary_ip.address=10.0.0.1/32" in body
    assert "secret_field" not in body and "leaf-104" not in body and "showing 3 of 5" in body
    assert ev[0].source["system"] == "netbox"


@respx.mock
async def test_path_params_are_escaped(netbox_dir):
    route = respx.get("http://netbox.test/api/dcim/devices/..%2F..%2Fadmin/").mock(
        return_value=httpx.Response(404))
    from app.db import session_scope

    async with session_scope() as s:
        r = Reasoner(s)
        try:
            with pytest.raises(httpx.HTTPStatusError):
                await r.call_tool("x_netbox_device", {"id": "../../admin"})
        finally:
            await close_clients(r)
    assert route.called


@respx.mock
async def test_the_model_uses_a_config_only_tool(netbox_dir):
    respx.get("http://netbox.test/api/dcim/devices/").mock(return_value=httpx.Response(200, json=DEVICES))
    script = Script(sse(calls(("x_netbox_devices", {"q": "leaf-101"}))),
                    sse(text("leaf-101 is in DC1 with 10.0.0.1/32 [L1].")))
    r, events = await ask(script, "Where is leaf-101 racked and what is its IP?")
    assert any(t["function"]["name"] == "x_netbox_devices" for t in script.bodies[0]["tools"])
    assert "NetBox" in script.bodies[0]["messages"][0]["content"]
    tool_msg = next(m for m in script.bodies[1]["messages"] if m["role"] == "tool")
    assert "leaf-101" in tool_msg["content"]


@respx.mock
async def test_contract_rows_hold_counts_only(netbox_dir):
    respx.get("http://netbox.test/api/dcim/devices/").mock(return_value=httpx.Response(200, json=DEVICES))
    rows = await contract.rest_rows()
    by = {(r.system, r.check): r for r in rows}
    assert by[("x_netbox", "devices")].status == "PASS" and by[("x_netbox", "devices")].count == 3
    assert "needs a parameter" in by[("x_netbox", "device")].note
    assert "leaf" not in str([r.__dict__ for r in rows])


def test_integrations_api(netbox_dir):
    from tests.test_api import _client, _login

    with _client() as c:
        st = c.get("/api/integrations", headers=_login(c)).json()
        assert {"aci", "ndo", "avi", "grafana", "netbox"} <= {i["name"] for i in st["integrations"]}
        assert c.post("/api/integrations/reload", headers=_login(c)).status_code == 403
        assert c.post("/api/integrations/reload", headers=_login(c, "admin.vivien")).status_code == 200
