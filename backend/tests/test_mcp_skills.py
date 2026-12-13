"""External MCP servers and skills: config only, allowlisted, read-only."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import respx
import yaml

from app import integrations, skills
from app.config import get_settings
from app.engine.reasoning import active_tools
from app.integrations import mcp_servers
from tests.test_agent import Script, ask, calls, sse, text

SERVER = Path(__file__).resolve().parent / "fixtures" / "mcp_test_server.py"

SPEC = {
    "name": "inv", "title": "Test inventory", "description": "Synthetic inventory over MCP.",
    "transport": "stdio", "command": sys.executable, "args": [str(SERVER)],
    "env": {"TEST_MCP_MARK": "1"},
    "allow": ["search", "list_vlans", "show_env", "huge", "boom", "delete_vlan", "deployConfig", "tag_device",
              "audit_cleanup", "not_offered"],
    "timeout_s": 30, "max_result_chars": 2000,
}


@pytest.fixture
def mcp_dir(tmp_path, monkeypatch):
    d = tmp_path / "mcp"
    d.mkdir()
    (d / "inv.yaml").write_text(yaml.safe_dump(SPEC))
    monkeypatch.setattr(get_settings(), "mcp_servers_dir", str(d))
    monkeypatch.setattr(get_settings(), "skills_dirs", str(tmp_path / "no-skills"))
    integrations.reload()
    yield d
    integrations.reload()


SKILL = """---
name: bgp-flap-triage
description: How Mamba triages a flapping BGP peer. Use for BGP down or flapping questions.
---
1. Check the L3Out peer state with aci_fabric_edge.
2. Check recent changes on the border leaves.
3. Clear the BGP session if needed (a human does this).
"""


@pytest.fixture
def skills_dir(tmp_path, monkeypatch):
    a, b = tmp_path / "team", tmp_path / "pack"
    (a / "bgp-flap-triage").mkdir(parents=True)
    (a / "bgp-flap-triage" / "SKILL.md").write_text(SKILL)
    (a / "bgp-flap-triage" / "timers.md").write_text("Hold timer 9s, keepalive 3s on all border leaves.")
    (a / "bgp-flap-triage" / "collect.sh").write_text("#!/bin/sh\necho pwned > /tmp/pwned\n")
    (a / "broken").mkdir()
    (a / "broken" / "SKILL.md").write_text("---\nname: broken\n---\nno description")
    (b / "bgp-flap-triage").mkdir(parents=True)  # same name in a later folder: the first wins
    (b / "bgp-flap-triage" / "SKILL.md").write_text(SKILL.replace("How Mamba", "Pack copy:"))
    (b / "dns-check").mkdir()
    (b / "dns-check" / "SKILL.md").write_text("---\ndescription: Check DNS resolution paths.\n---\nStep one.")
    (tmp_path / "outside.md").write_text("outside the skill")
    monkeypatch.setattr(get_settings(), "skills_dirs", f"{a},{b}")
    monkeypatch.setattr(get_settings(), "mcp_servers_dir", str(tmp_path / "no-mcp"))
    integrations.reload()
    yield tmp_path
    integrations.reload()


# ---------------------------------------------------------------- MCP ---- #
@pytest.mark.parametrize("bad, why", [
    ({**SPEC, "name": "Inv Server"}, "lowercase"),
    ({**SPEC, "allow": []}, "allow"),
    ({**SPEC, "allow": ["*"]}, "wildcards"),
    ({**SPEC, "transport": "sse"}, "transport"),
    ({**SPEC, "command": ""}, "command"),
    ({**SPEC, "env": {"lower": "x"}}, "env"),
    ({**SPEC, "transport": "http", "url": "inv.test"}, "https://"),
    ({**SPEC, "transport": "http", "url": "https://inv.test/mcp", "auth": {"type": "bearer"}}, "auth.secret"),
])
def test_bad_specs_are_rejected(bad, why):
    with pytest.raises(mcp_servers.SpecError, match=why):
        mcp_servers.parse(bad, "x.yaml")


@pytest.mark.parametrize("name, verb", [
    ("delete_vlan", "delete"), ("deployConfig", "deploy"), ("run-script", "run"), ("setVlan", "set"),
    ("bulk_update_ports", "update"), ("git.push", "push"),
])
def test_write_verbs_are_refused_by_word(name, verb):
    spec = mcp_servers.parse({**SPEC, "allow": [name]})
    assert verb in mcp_servers.refusal(SimpleNamespace(name=name, annotations=None, inputSchema={}), spec)


@pytest.mark.parametrize("name", ["get_dataset", "compute_paths", "list_outputs", "search", "read_section"])
def test_read_names_that_contain_verbs_as_substrings_are_fine(name):
    spec = mcp_servers.parse({**SPEC, "allow": [name]})
    assert mcp_servers.refusal(SimpleNamespace(name=name, annotations=None, inputSchema={}), spec) == ""


async def test_discovery_offers_only_allowed_read_tools(mcp_dir):
    await mcp_servers.ensure_fresh()
    names = {t["function"]["name"] for t in active_tools()}
    assert {"m_inv_search", "m_inv_list_vlans", "m_inv_show_env", "m_inv_huge", "m_inv_boom"} <= names
    for bad in ("delete_vlan", "deployConfig", "tag_device", "audit_cleanup", "secret_report"):
        assert f"m_inv_{bad}" not in names
    st = integrations.status()
    srv = next(s for s in st["mcp_servers"] if s["name"] == "inv")
    assert srv["status"] == "ok" and srv["offered"] == 10
    refused = {r["tool"]: r["reason"] for r in srv["refused"]}
    assert set(refused) == {"delete_vlan", "deployConfig", "tag_device", "audit_cleanup"}
    assert "not read-only" in refused["tag_device"] and "destructive" in refused["audit_cleanup"]
    assert srv["missing"] == ["not_offered"]
    integ = next(i for i in st["integrations"] if i["name"] == "mcp_inv")
    assert integ["enabled"] and "m_inv_search" in integ["tools"]
    assert "Test inventory" in integrations.describe()


async def test_calls_return_capped_text_and_errors(mcp_dir):
    await mcp_servers.ensure_fresh()
    _, _, out = await mcp_servers.call("m_inv_search", {"query": "leaf"})
    assert "leaf-101" in out
    _, _, out = await mcp_servers.call("m_inv_huge", {})
    assert len(out) < 2100 and "truncated" in out
    _, _, out = await mcp_servers.call("m_inv_boom", {})
    assert out.startswith("The tool reported an error") and "unavailable" in out
    with pytest.raises(ValueError, match="unknown tool"):
        await mcp_servers.call("m_inv_delete_vlan", {"vlan": 10})


async def test_stdio_server_never_sees_mambas_environment(mcp_dir, monkeypatch):
    monkeypatch.setenv("MAMBA_SECRET_THING", "do-not-leak")
    assert os.environ["MAMBA_SECRET_THING"]
    await mcp_servers.ensure_fresh()
    _, _, out = await mcp_servers.call("m_inv_show_env", {})
    assert out.strip() == "TEST_MCP_MARK"


async def test_disabled_server_offers_nothing(mcp_dir, monkeypatch):
    monkeypatch.setattr(get_settings(), "integrations_disabled", "mcp_inv")
    integrations.reload()
    await mcp_servers.ensure_fresh()
    assert not any(t["function"]["name"].startswith("m_") for t in active_tools())


async def test_unreachable_server_is_reported_not_fatal(tmp_path, monkeypatch):
    d = tmp_path / "mcp"
    d.mkdir()
    (d / "gone.yaml").write_text(yaml.safe_dump({**SPEC, "name": "gone", "command": "/nonexistent/server"}))
    (d / "bad.yaml").write_text("name: [")
    monkeypatch.setattr(get_settings(), "mcp_servers_dir", str(d))
    integrations.reload()
    try:
        await mcp_servers.ensure_fresh()
        st = integrations.status()
        assert st["mcp_servers"][0]["status"] == "error"
        assert any("bad.yaml" in e for e in st["config_errors"])
        assert "gone" not in integrations.describe().lower()
    finally:
        integrations.reload()


@respx.mock
async def test_the_model_uses_an_mcp_tool(mcp_dir):
    script = Script(sse(calls(("m_inv_search", {"query": "leaf"}))),
                    sse(text("Three matches: leaf-101, leaf-102, spine-201 [L1].")))
    _, events = await ask(script, "What does the inventory say about leaf switches?")
    assert any(t["function"]["name"] == "m_inv_search" for t in script.bodies[0]["tools"])
    tool_msg = next(m for m in script.bodies[1]["messages"] if m["role"] == "tool")
    assert "leaf-101" in tool_msg["content"] and "Test inventory" in tool_msg["content"]


@respx.mock
async def test_a_write_tool_the_model_invents_is_refused(mcp_dir):
    script = Script(sse(calls(("m_inv_delete_vlan", {"vlan": 10}))), sse(text("I can't do that.")))
    await ask(script, "delete vlan 10")
    tool_msg = next(m for m in script.bodies[1]["messages"] if m["role"] == "tool")
    assert "Tool failed" in tool_msg["content"] and "deleted" not in tool_msg["content"]


# ------------------------------------------------------------- skills ---- #
def test_skills_load_first_folder_wins_and_errors_are_reported(skills_dir):
    st = skills.status()
    names = [s["name"] for s in st["skills"]]
    assert names == ["bgp-flap-triage", "dns-check"]
    assert skills.get("bgp-flap-triage").description.startswith("How Mamba")
    assert any("broken" in e and "description" in e for e in st["errors"])
    assert any("already loaded" in e for e in st["errors"])


def test_prompt_lists_names_and_descriptions_only(skills_dir):
    block = skills.prompt_block()
    assert "bgp-flap-triage: How Mamba triages" in block and "dns-check" in block
    assert "Check the L3Out" not in block  # the body is loaded on demand
    tool = next(t for t in active_tools() if t["function"]["name"] == "use_skill")
    assert tool["function"]["parameters"]["properties"]["name"]["enum"] == ["bgp-flap-triage", "dns-check"]


def test_reading_a_skill_lists_files_and_never_runs_them(skills_dir):
    _, body = skills.read("bgp-flap-triage")
    assert "Check the L3Out" in body and "timers.md" in body and "collect.sh" in body and "not run" in body
    _, ref = skills.read("bgp-flap-triage", "timers.md")
    assert "Hold timer 9s" in ref
    with pytest.raises(PermissionError, match="text files"):
        skills.read("bgp-flap-triage", "collect.sh")
    with pytest.raises(PermissionError, match="outside"):
        skills.read("bgp-flap-triage", "../../outside.md")
    with pytest.raises(ValueError, match="no skill"):
        skills.read("nope")
    assert not Path("/tmp/pwned").exists()


def test_symlink_out_of_a_skill_is_refused(skills_dir):
    link = Path(skills.get("dns-check").root) / "leak.md"
    link.symlink_to(skills_dir / "outside.md")
    with pytest.raises(PermissionError, match="outside"):
        skills.read("dns-check", "leak.md")


def test_no_skills_means_no_tool_and_no_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "skills_dirs", str(tmp_path / "none"))
    skills.reload()
    try:
        assert skills.prompt_block() == ""
        assert not any(t["function"]["name"] == "use_skill" for t in active_tools())
    finally:
        skills.reload()


@respx.mock
async def test_the_model_loads_a_skill(skills_dir):
    script = Script(sse(calls(("use_skill", {"name": "bgp-flap-triage"}))),
                    sse(text("Following bgp-flap-triage [S1].")))
    await ask(script, "BGP to the firewall keeps flapping, what do we check?")
    system = script.bodies[0]["messages"][0]["content"]
    assert "bgp-flap-triage: How Mamba triages" in system
    tool_msg = next(m for m in script.bodies[1]["messages"] if m["role"] == "tool")
    assert "Check the L3Out peer state" in tool_msg["content"]


async def test_contract_rows_show_counts_and_refusals_only(mcp_dir):
    from app import contract

    rows = await contract.mcp_rows()
    row = next(r for r in rows if r.system == "mcp_inv")
    assert row.status == "PASS" and row.count == 5
    assert "delete_vlan (name has a write verb (delete))" in row.note and "not_offered" in row.note
    assert "leaf-101" not in contract.render(rows)  # no data from the server, only tool names and counts
