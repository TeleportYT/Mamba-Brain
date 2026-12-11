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
