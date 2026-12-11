"""Agent mode: the model picks the read-only tools itself.

A scripted OpenAI-compatible endpoint (respx) plays the model. It sees the real tool
definitions and the real tool results, so these tests prove the plumbing: nothing in the
engine matches keywords or object-name patterns to decide what to read.
"""

import json

import httpx
import respx

from app.config import LLMClient
from app.db import session_scope
from app.engine.reasoning import TOOLS, Reasoner, close_clients
from app.ingestion.smb_watcher import index_once

URL = "http://llm:8000/v1/chat/completions"


def sse(*chunks: dict) -> bytes:
    return b"".join(b"data: " + json.dumps({"choices": [c]}).encode() + b"\n\n" for c in chunks) + b"data: [DONE]\n\n"


def text(t: str) -> dict:
    return {"delta": {"content": t}}


def calls(*items: tuple[str, dict]) -> dict:
    return {"delta": {"tool_calls": [
        {"index": i, "id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
        for i, (n, a) in enumerate(items)]}}


class Script:
    """Replays one response per model call and records every request body."""

    def __init__(self, *responses):
        self.responses, self.bodies = list(responses), []

    def __call__(self, req: httpx.Request):
        body = json.loads(req.content)
        self.bodies.append(body)
        r = self.responses.pop(0)
        return r(body) if callable(r) else httpx.Response(200, content=r)


async def ask(script: Script, question: str, **kw):
    respx.post(URL).mock(side_effect=script)
    async with session_scope() as s:
        await index_once(s)
        r = Reasoner(s)
        r.llm = LLMClient(provider="openai_compat", base_url="http://llm:8000/v1", model="m", **kw)
        events = [ev async for ev in r.run(question)]
        await close_clients(r)
    return r, events


def answer(events) -> str:
    return "".join(e["text"] for e in events if e["type"] == "token")


@respx.mock
async def test_model_chooses_tools_for_any_phrasing():
    # no object names, no keywords from the old pipeline: the model decides what to read
    script = Script(
        sse(text("Let me look."),
            calls(("aci_fabric_inventory", {}), ("avi_virtual_services", {"only_unhealthy": True}))),
        sse(calls(("aci_faults", {"contains": "node-102"}))),
        sse(text("**Verdict:** Partly. DC1 has an inactive node [L1] [C1]."), text(" Shop VIP is down [L3].")),
    )
    r, events = await ask(script, "anything weird going on with the kit today?")
    assert r.mode == "agent"
    # every turn offered the read-only tools; the first carried the system prompt with the time and sites
    assert all(b["tools"] == TOOLS for b in script.bodies)
    sysmsg = script.bodies[0]["messages"][0]["content"]
    assert "The Watcher" in sysmsg and "DC1" in sysmsg and "DC2" in sysmsg and "Right now it is" in sysmsg
    # the tool results went back to the model as tool messages, numbered for citation
    tool_msgs = [m for m in script.bodies[1]["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c0", "c1"]
    assert "[L1] APIC fabric inventory - site DC1" in tool_msgs[0]["content"]
    assert "Inactive fabric node(s) at site DC1" in tool_msgs[0]["content"]  # pre-flight check rides along
    assert "Avi VS" in tool_msgs[1]["content"]
    # the preamble before the tool calls is not shown as the answer
    out = answer(events)
    assert out.startswith("**Verdict:** Partly") and "Let me look" not in out
    traces = [e["detail"] for e in events if e["type"] == "trace"]
    assert "aci_fabric_inventory()" in traces and "avi_virtual_services(only_unhealthy=True)" in traces
    assert "aci_faults(contains=node-102)" in traces
    cites = [c["title"] for c in [e for e in events if e["type"] == "citations"][-1]["citations"]]
    assert "APIC fabric inventory - site DC2 (pods, nodes, versions)" in cites
    assert "ACI sites run different releases" in cites
    assert events[-1]["type"] == "done"


@respx.mock
async def test_any_naming_convention_works():
    # objects named without EPG_/vs-/pool- prefixes are still found through substring filters
    script = Script(
        sse(calls(("aci_tenants_epgs_bds", {"name_contains": "web"}), ("avi_pools", {"name_contains": "pay"}),
                  ("search_team_docs", {"query": "contract change rollback standard"}))),
        sse(text("ok")),
    )
    _, events = await ask(script, "is the web tier redundant?")
    tool_msgs = {m["tool_call_id"]: m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool"}
    assert "EPG_WEB" in tool_msgs["c0"] and "(filtered)" in tool_msgs["c0"]
    assert "Avi pool pool-payments" in tool_msgs["c1"] and "No redundancy" in tool_msgs["c1"]
    assert "[S1]" in tool_msgs["c2"]


@respx.mock
async def test_small_talk_needs_no_tools_and_one_call():
    script = Script(sse(text("Hi! Want me to check the critical alerts?")))
    r, events = await ask(script, "hey there, how's the night shift going?")
    assert len(script.bodies) == 1 and r.evidence == []
    assert answer(events) == "Hi! Want me to check the critical alerts?"


@respx.mock
async def test_endpoint_without_tool_calling_falls_back_to_guided():
    def reject_tools(body):
        if "tools" in body:
            return httpx.Response(400, json={"error": "tools not supported"})
        if body.get("response_format"):
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
        return httpx.Response(200, content=sse(text("guided answer")))

    script = Script(*[reject_tools] * 10)
    r, events = await ask(script, "How many sites/pods does our ACI fabric have?", reasoning_effort="low")
    assert r.mode == "guided" and r.llm.tools_supported is False
    assert answer(events) == "guided answer"
    assert any(t["title"].startswith("APIC fabric inventory") for t in
               [e for e in events if e["type"] == "citations"][-1]["citations"])


@respx.mock
async def test_tool_budget_forces_an_answer(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "llm_tool_rounds", 2)
    loop = sse(calls(("grafana_alerts", {})))
    script = Script(loop, loop, sse(text("final")))
    _, events = await ask(script, "keep digging")
    assert len(script.bodies) == 3 and "tools" not in script.bodies[2]
    assert "Tool budget used up" in script.bodies[2]["messages"][-1]["content"]
    assert answer(events) == "final"


@respx.mock
async def test_bad_tool_call_is_reported_to_the_model_not_fatal():
    script = Script(sse(calls(("delete_everything", {"x": 1}), ("aci_find_endpoint", {"ip_or_mac": "10.10.20.15"}))),
                    sse(text("done")))
    _, events = await ask(script, "where is 10.10.20.15?")
    tool_msgs = [m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool"]
    assert tool_msgs[0].startswith("Tool failed: ValueError: unknown tool")
    assert "APIC endpoint lookup 10.10.20.15" in tool_msgs[1]
    assert answer(events) == "done"


@respx.mock
async def test_long_answer_streams_without_waiting_for_the_end():
    long = "x" * 450
    script = Script(sse(text(long), text("tail")))
    _, events = await ask(script, "explain ACI multi-site in depth")
    toks = [e["text"] for e in events if e["type"] == "token"]
    assert toks == [long, "tail"]


def test_tools_are_read_only_and_described():
    names = {t["function"]["name"] for t in TOOLS}
    assert not any(w in n for n in names for w in ("set", "delete", "post", "put", "create", "update", "push"))
    for t in TOOLS:
        assert len(t["function"]["description"]) > 30 and t["function"]["parameters"]["type"] == "object"


async def test_eval_runner_plumbing(tmp_path):
    from app import evals

    q = tmp_path / "q.json"
    q.write_text(json.dumps({"questions": [{"q": "Which virtual service is down?", "facts": [["vs-payments"]]},
                                           {"q": "hi", "facts": [["nope-not-there"]], "live": False}]}))
    out = tmp_path / "r.json"
    assert await evals.main(["--set", str(q), "--json", str(out), "--min-pass", "0", "--quiet"]) == 0
    res = json.loads(out.read_text())
    assert [r["mode"] for r in res] == ["guided", "guided"] and res[1]["missing"] == [["nope-not-there"]]
    for name in ("dev", "heldout"):
        assert json.loads((evals.SETS / f"{name}.json").read_text())["questions"]


@respx.mock
async def test_results_state_facts_the_model_would_otherwise_guess():
    # the eval run on real GLM showed slips: node-1202 called a leaf, leaf-302 put in pod-1,
    # pool-intranet called single-member, and an alert age recomputed wrongly
    script = Script(
        sse(calls(("aci_faults", {"site": "DC2"}), ("aci_fabric_inventory", {"name_contains": "leaf-302"}),
                  ("avi_pools", {"name_contains": "intranet"}), ("grafana_alerts", {}))),
        sse(text("ok")),
    )
    r, _ = await ask(script, "status?")
    tool = {m["tool_call_id"]: m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool"}
    assert "[node-1202 = dc2-spine-2, spine, pod-1]" in tool["c0"] and "ago)" in tool["c0"]
    assert "leaf-302 leaf pod-2" in tool["c1"]
    assert "Reduced redundancy: Avi pool pool-intranet" in tool["c2"] and "Only 1 of 2" in tool["c2"]
    assert "No redundancy: Avi pool pool-intranet" not in tool["c2"]
    assert "since " in tool["c3"] and "ago)" in tool["c3"] and "for 6m" not in tool["c3"]
    # one round of tools, timed; the nodes list was read once although two tools needed it
    assert [x["tools"] for x in r.timing["rounds"]] == [4, 0] and r.timing["first_words_s"] is not None
    assert list(r._memo).count("nodes") == 1


def test_when_is_local_with_age():
    from datetime import UTC, datetime, timedelta

    from app.engine.reasoning import _when

    out = _when((datetime.now(UTC) - timedelta(hours=2, minutes=5)).isoformat())
    assert out.startswith("since ") and out.endswith("(2h 5m ago)")
    assert _when("") == "" and _when("garbage").startswith("since garbage")


async def test_eval_flags_wrong_facts(tmp_path):
    from app import evals

    q = tmp_path / "q.json"
    q.write_text(json.dumps({"questions": [
        {"q": "Which virtual service is down?", "facts": [], "wrong": ["stub LLM"]}]}))
    out = tmp_path / "r.json"
    assert await evals.main(["--set", str(q), "--json", str(out), "--min-pass", "1", "--quiet",
                             "--repeat", "2"]) == 1
    res = json.loads(out.read_text())
    assert len(res) == 2 and res[0]["wrong"] == ["stub LLM"] and not res[0]["pass"]


@respx.mock
async def test_eval_counts_endpoint_failures_apart(tmp_path, monkeypatch):
    from app import evals

    monkeypatch.setattr(evals.Reasoner, "_use_agent", lambda self: True)
    real_init = evals.Reasoner.__init__

    def init(self, *a, **k):
        real_init(self, *a, **k)
        self.llm = LLMClient(provider="openai_compat", base_url="http://llm:8000/v1", model="m", retries=0)
    monkeypatch.setattr(evals.Reasoner, "__init__", init)
    respx.post(URL).mock(side_effect=httpx.ReadTimeout("queue"))
    q = tmp_path / "q.json"
    q.write_text(json.dumps({"questions": [{"q": "status?", "facts": []}]}))
    out = tmp_path / "r.json"
    assert await evals.main(["--set", str(q), "--json", str(out), "--quiet"]) == 1  # nothing answered
    assert json.loads(out.read_text())[0]["status"] == "ENDPOINT"


async def test_audit_log_per_site_and_window():
    from app.connectors.aci_apic import ApicFabric
    from app.engine.reasoning import _since

    fab = ApicFabric.from_settings()
    try:
        day = await fab.audit_log(_since(24))
        hour = await fab.audit_log(_since(1))
    finally:
        await fab.aclose()
    assert {r["site"] for r in day} == {"DC1", "DC2"} and len(day) == 5  # older ones are out
    assert [r["user"] for r in hour] == ["netops-dana"] and "100G" in hour[0]["changeSet"]
    assert [r["created"] for r in day] == sorted((r["created"] for r in day), reverse=True)


@respx.mock
async def test_what_changed_tool_links_changes_to_faults():
    script = Script(sse(calls(("aci_recent_changes", {"hours": 8}), ("aci_faults", {}))), sse(text("ok")))
    _, events = await ask(script, "did someone break something today?")
    tool = {m["tool_call_id"]: m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool"}
    assert "APIC configuration changes (last 8h)" in tool["c0"]
    assert "netops-dana modification uni/infra/hpaths-101_eth1_49" in tool["c0"] and "ago)" in tool["c0"]
    assert "unicastRoute (Old: no, New: yes)" in tool["c0"] and "[DC2]" in tool["c0"]
    assert "F0532" in tool["c1"]  # the model sees the link-down right after the speed change


async def test_guided_mode_answers_what_changed():
    async with session_scope() as s:
        r = Reasoner(s)
        events = [ev async for ev in r.run("What changed on the fabric in the last day?")]
        await close_clients(r)
    cites = [c["title"] for c in [e for e in events if e["type"] == "citations"][-1]["citations"]]
    assert "APIC configuration changes (last 24h)" in cites


async def test_mcp_recent_changes_tool():
    from app.mcp.server import get_aci_recent_changes

    fn = getattr(get_aci_recent_changes, "fn", get_aci_recent_changes)
    rows = await fn(hours=24, contains="BD_APP")
    assert rows and all("BD_APP" in r["affected"] for r in rows) and {r["site"] for r in rows} == {"DC1"}
