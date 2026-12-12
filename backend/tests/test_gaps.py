"""Knowledge gaps: what The Watcher couldn't answer is logged, grouped, shown, taught and closed on approval."""

from datetime import UTC, datetime, timedelta

import respx
from sqlmodel import delete

from app.db import session_scope
from app.engine import gaps
from app.engine.digest import collect
from app.models import KnowledgeGap
from tests.test_agent import Script, ask, calls, sse, text
from tests.test_api import _client, _login
from tests.test_feedback import _ask


async def _clear():
    async with session_scope() as s:
        await s.exec(delete(KnowledgeGap))
        await s.commit()


def test_detect_signals_and_ignores_normal_answers():
    assert gaps.detect("**Verdict:** Unverifiable: the evidence has no NTP settings.")[0] == "unverifiable"
    r = gaps.detect("**Verdict:** Partly. I couldn't find a runbook for the Avi SE upgrade [S1].")
    assert r == ("said_missing", "I couldn't find a runbook for the Avi SE upgrade [S1].")
    assert gaps.detect("The team docs have no documentation on the DR failover order.")[0] == "said_missing"
    assert gaps.detect("לא מצאתי תיעוד לנוהל הזה.")[0] == "said_missing"
    # a live problem that mentions "missing" is not a knowledge gap
    assert gaps.detect("**Verdict:** Confirmed. EPG_LEGACY is missing its port group on DVS-PROD [L1].") is None
    assert gaps.detect("**Verdict:** Confirmed. BGP on node-202 is idle [L2].") is None


async def test_similar_questions_group_and_errors_are_not_gaps():
    await _clear()
    async with session_scope() as s:
        a = await gaps.observe(s, "What is the NTP server for the DC1 fabric?",
                               "**Verdict:** Unverifiable: no NTP documentation.", "engineer", 1)
        q2, said = "which NTP server does the DC1 fabric use", "I couldn't find it."
        b = await gaps.observe(s, q2, said, "engineer.b", 2)
        again = await gaps.observe(s, q2, said, "engineer.b", 2)
        other = await gaps.observe(s, "Who owns the Avi SE group upgrades?", "Not documented in the team docs.",
                                   "engineer", 3)
        assert await gaps.observe(s, "What is the NTP server?", "", "x", 4, error="LLM timeout") is None
        assert await gaps.observe(s, "hi", "I don't know.", "x", 5) is None  # small talk
        assert a.id == b.id == again.id and again.times == 2 and again.asked_by == ["engineer", "engineer.b"]
        assert other.id != a.id
        top = await gaps.top(s)
        assert [g.id for g in top] == [a.id, other.id]


def test_api_teach_closes_the_gap_on_approval_and_thumbs_down_is_a_gap():
    import asyncio

    asyncio.run(_clear())
    with _client() as c:
        eng, adm = _login(c), _login(c, "admin.vivien")
        q = "What is the escalation contact for the DR site power?"
        turn = _ask(c, eng, q)
        url = f"/api/chat/turns/{turn}/feedback"
        c.post(url, headers=eng, json={"rating": "down", "reason": "incomplete", "comment": "nothing about DR power"})
        g = c.get("/api/knowledge/gaps", headers=eng).json()["gaps"][0]
        assert g["question"] == q and g["reason"] == "thumbs_down" and g["status"] == "open" and g["times"] == 1
        assert g["missing"] == "nothing about DR power"

        gid = g["id"]
        t = f"/api/knowledge/gaps/{gid}/teach"
        assert c.post(t, headers=eng, json={"content": "short"}).status_code == 400
        r = c.post(t, headers=eng, json={"content": "DR site power: call the facilities desk, ext 4410, 24/7."})
        assert r.status_code == 200 and r.json()["gap"]["status"] == "pending"
        pid = r.json()["proposal_id"]
        prop = next(p for p in c.get("/api/memory/proposals", headers=adm).json() if p["id"] == pid)
        assert f"gap:{gid}" in prop["tags"] and q in prop["content"] and "ext 4410" in prop["content"]
        assert c.post(f"/api/memory/proposals/{pid}/approve", headers=adm, json={}).status_code == 200
        closed = c.get("/api/knowledge/gaps?status=closed", headers=eng).json()
        assert closed["gaps"][0]["id"] == gid and closed["gaps"][0]["closed_by"] == "admin.vivien"
        assert closed["counts"]["closed"] >= 1
        assert c.post(t, headers=eng, json={"content": "x" * 40}).status_code == 404  # already closed

        # dismiss: admin only
        turn2 = _ask(c, eng, "Which vendor supports the old tape library in DC2?")
        c.post(f"/api/chat/turns/{turn2}/feedback", headers=eng, json={"rating": "down", "reason": "outdated"})
        g2 = c.get("/api/knowledge/gaps", headers=eng).json()["gaps"][0]
        assert c.post(f"/api/knowledge/gaps/{g2['id']}/dismiss", headers=eng).status_code == 403
        assert c.post(f"/api/knowledge/gaps/{g2['id']}/dismiss", headers=adm).json()["status"] == "dismissed"
        assert c.get("/api/knowledge/gaps?status=bogus", headers=eng).status_code == 400


def test_chat_answers_that_say_evidence_is_missing_are_logged(monkeypatch):
    import asyncio

    asyncio.run(_clear())
    monkeypatch.setattr(gaps, "detect", lambda answer: ("said_missing", "no runbook for this"))
    with _client() as c:
        eng = _login(c)
        turn = _ask(c, eng, "How do we fail over the payments VIP to DC2?")
        g = c.get("/api/knowledge/gaps", headers=eng).json()["gaps"][0]
        assert g["turn_ids"] == [turn] and g["missing"] == "no runbook for this" and g["asked_by"] == ["engineer"]


async def test_digest_lists_gaps_asked_in_the_window():
    await _clear()
    async with session_scope() as s:
        await gaps.record(s, "What is the NTP server for the DC1 fabric?", "unverifiable", "", "engineer")
        f = await collect(s, datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC) + timedelta(minutes=1))
    assert f.gaps and f.gaps[0]["question"].startswith("What is the NTP server")


@respx.mock
async def test_the_watcher_can_say_what_it_does_not_know():
    await _clear()
    async with session_scope() as s:
        await gaps.record(s, "What is the NTP server for the DC1 fabric?", "unverifiable", "no NTP docs", "engineer")
    script = Script(sse(calls(("knowledge_gaps", {}))),
                    sse(text("I still don't know the DC1 NTP server [L1]; please teach me.")))
    await ask(script, "What should the team document for you?")
    tool = next(m["content"] for m in script.bodies[1]["messages"] if m["role"] == "tool")
    assert "NTP server for the DC1 fabric" in tool and "missing: no NTP docs" in tool


async def test_demo_seed_only_once():
    await _clear()
    async with session_scope() as s:
        assert await gaps.seed_demo(s) == 3
        assert await gaps.seed_demo(s) == 0
        assert (await gaps.top(s))[0].question.startswith("What is the NTP server")
    await _clear()
