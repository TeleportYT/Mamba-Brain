"""Runbook-guided investigations: procedures are parsed into check / change / escalate steps, found by name
or symptom, followed by The Watcher with its read-only tools, and run as investigation tasks."""

import respx

from app.db import session_scope
from app.engine import learning, procedures
from app.engine.reasoning import active_tools
from app.ingestion.smb_watcher import index_once
from tests.test_agent import Script, ask, calls, sse, text
from tests.test_api import _client, _login


def test_steps_are_classified():
    t = ("RB-X  Something\n\nSymptoms: it hurts.\n\n1. Check the faults on the leaf\n2. Verify whether a change\n"
         "   was made last night.\n3. Replace the optic in a change window.\n4. Escalate to the vendor TAC.\n"
         "5. Disable the member.\n\nRollback: put it back.\n")
    p = procedures.parse("doc:1", "RB-X", t, "runbook", "/docs/Runbooks/x.txt")
    assert [(s.n, s.kind) for s in p.steps] == [(1, "check"), (2, "check"), (3, "change"), (4, "escalate"),
                                                (5, "change")]
    assert p.steps[1].text == "Verify whether a change was made last night."  # wrapped line joined
    assert p.symptoms == "it hurts." and p.rollback == "put it back."
    he = procedures.parse("doc:2", "RB-HE", "1. לבדוק את התקלות במתג\n2. להחליף את הכבל\n", "runbook", "x")
    assert [s.kind for s in he.steps] == ["check", "change"]


async def test_runbooks_and_taught_procedures_are_found():
    async with session_scope() as s:
        await index_once(s)
        names = {p.title.split()[0] for p in await procedures.all_procedures(s)}
        assert {"RB-SHOP-01", "RB-NET-02", "RB-LB-03"} <= names
        p = await learning.stage(s, "1. Check the BGP neighbours on the border leaves.\n2. Clear the BGP session "
                                 "only with the network lead's approval.", "procedure", "taught", "engineer")
    with _client() as c:
        r = c.post(f"/api/memory/proposals/{p.id}/approve", headers=_login(c, "admin.vivien"), json={})
        assert r.status_code == 200
    async with session_scope() as s:
        procs = {x.id: x for x in await procedures.all_procedures(s)}
        kn = procs[f"knowledge:{p.id}"]
        assert kn.source == "knowledge" and [st.kind for st in kn.steps] == ["check", "change"]
        assert (await procedures.find(s, "RB-NET-02"))[0].title.startswith("RB-NET-02")


@respx.mock
async def test_the_watcher_follows_the_runbook_and_leaves_changes_to_humans():
    script = Script(sse(calls(("follow_procedure", {"symptom_or_name": "RB-NET-02"}))),
                    sse(calls(("aci_faults", {"contains": "border-leaf-201"}), ("aci_recent_changes", {"hours": 24}))),
                    sse(text("✓ 1. Faults: F0532 on eth1/49 [L1]\n...\nFor a human: 7. replace the optic.")))
    r, events = await ask(script, "border-leaf-201 uplink keeps flapping, what do we do?")
    assert "follow_procedure" in script.bodies[0]["messages"][0]["content"]  # the checklist rule is in the prompt
    tool_msgs = [m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool"]
    proc = next(t for t in tool_msgs if "RB-NET-02" in t)
    assert "CHECK (run it with your read-only tools)" in proc and "CHANGE (do NOT do it: for a human)" in proc
    assert "Rollback:" in proc
    assert any(c["title"].startswith("Procedure: RB-NET-02") for e in events if e.get("type") == "citations"
               for c in e["citations"])


def test_tool_offered_and_api():
    assert "follow_procedure" in {t["function"]["name"] for t in active_tools()}
    with _client() as c:
        h = _login(c)
        procs = c.get("/api/procedures", headers=h).json()
        net = next(p for p in procs if p["title"].startswith("RB-NET-02"))
        assert [s["kind"] for s in net["steps"]].count("change") == 1
        assert c.post("/api/investigations", headers=h, json={"procedure_id": "doc:999999"}).status_code == 404
        t = c.post("/api/investigations", headers=h, json={"procedure_id": net["id"],
                                                           "target": "border-leaf-201 eth1/49"}).json()
        assert t["assignee"] == "mamba" and "RB-NET-02" in t["detail"] and "border-leaf-201" in t["title"]
