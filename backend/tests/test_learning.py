"""The learning loop: engineers teach, The Watcher proposes, admins approve, and what it learned is visible,
used in answers, and can be retired."""

import respx

from app.db import session_scope
from app.engine import learning
from app.engine.reasoning import active_tools
from tests.test_agent import Script, ask, calls, sse, text
from tests.test_api import _client, _login


def test_teach_approve_list_retire():
    with _client() as c:
        eng, adm = _login(c), _login(c, "admin.vivien")
        assert c.post("/api/knowledge/teach", headers=eng, json={"content": "short", "kind": "fact"}).status_code == 400
        assert c.post("/api/knowledge/teach", headers=eng,
                      json={"content": "x" * 30, "kind": "rumour"}).status_code == 400
        r = c.post("/api/knowledge/teach", headers=eng, json={
            "content": "Border leaves 201/202 in DC1 peer with the WAN routers over OSPF area 0.0.0.10.",
            "kind": "fact", "tags": ["dc1", "wan"]})
        assert r.status_code == 200
        pid = r.json()["id"]
        assert "kind:fact" in r.json()["tags"] and "source:taught" in r.json()["tags"]
        # same text again while pending: no duplicate
        again = c.post("/api/knowledge/teach", headers=eng, json={
            "content": "Border leaves 201/202 in DC1 peer with the WAN routers over OSPF area 0.0.0.10.",
            "kind": "fact"}).json()
        assert again["id"] == pid
        assert c.get("/api/knowledge/learned", headers=eng).json()["pending"] >= 1
        assert c.post(f"/api/memory/proposals/{pid}/approve", headers=adm, json={}).status_code == 200
        got = c.get("/api/knowledge/learned", headers=eng).json()
        item = next(i for i in got["items"] if i["id"] == pid)
        assert item["kind"] == "fact" and item["source"] == "taught" and item["taught_by"] == "engineer"
        assert item["approved_by"] == "admin.vivien" and item["tags"] == ["dc1", "wan"]
        assert got["by_kind"]["fact"] >= 1
        # retire: admin only, and it leaves the knowledge base
        assert c.post(f"/api/knowledge/{pid}/retire", headers=eng, json={}).status_code == 403
        r = c.post(f"/api/knowledge/{pid}/retire", headers=adm, json={"note": "WAN moved to BGP"})
        assert r.status_code == 200 and r.json()["review_note"] == "retired: WAN moved to BGP"
        assert pid not in [i["id"] for i in c.get("/api/knowledge/learned", headers=eng).json()["items"]]
        assert c.post(f"/api/knowledge/{pid}/retire", headers=adm, json={}).status_code == 404


def test_propose_learning_is_a_core_tool():
    tool = next(t for t in active_tools() if t["function"]["name"] == "propose_learning")
    assert tool["function"]["parameters"]["required"] == ["statement", "kind"]


@respx.mock
async def test_the_watcher_proposes_what_a_colleague_told_it():
    statement = "Payments traffic must never cross the DC1-DC2 interconnect; it stays local to each site."
    script = Script(sse(calls(("propose_learning", {"statement": statement, "kind": "preference",
                                                    "why": "affects any stretched EPG design"}),
                              ("propose_learning", {"statement": statement + " (2)", "kind": "fact"}),
                              ("propose_learning", {"statement": statement + " (3)", "kind": "fact"}))),
                    sse(text("Noted. I proposed it as team knowledge for an admin to approve [L1].")))
    r, events = await ask(script, "FYI: " + statement)
    async with session_scope() as s:
        from sqlmodel import select

        from app.models import MemoryProposal

        rows = (await s.exec(select(MemoryProposal).where(MemoryProposal.submitted_by == learning.WATCHER))).all()
    mine = [p for p in rows if p.content.startswith(statement)]
    assert len(mine) == 2  # capped per answer
    p = next(x for x in mine if "kind:preference" in x.tags)
    assert "source:watcher" in p.tags and "Why it matters: affects any stretched EPG design" in p.content
    tool_msgs = [m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool"]
    assert any("staged as proposal" in t for t in tool_msgs) and any("at most 2" in t for t in tool_msgs)


async def test_usage_counts_follow_citations():
    from app.models import ChatTurn

    async with session_scope() as s:
        s.add(ChatTurn(conversation_id="u1", username="e", role="assistant", content="a",
                       citations=[{"source": {"path": "memory://proposal/9001"}},
                                  {"source": {"path": "memory://proposal/9001"}},
                                  {"source": {"path": "/docs/x.docx"}}]))
        s.add(ChatTurn(conversation_id="u2", username="e", role="assistant", content="b",
                       citations=[{"source": {"path": "memory://proposal/9001"}}]))
        await s.commit()
        counts = await learning.usage_counts(s)
    assert counts[9001] == 2
