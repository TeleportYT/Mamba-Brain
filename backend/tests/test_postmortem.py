"""Postmortem drafts from recorded facts only, staged for approval, and the links around an incident."""

import respx
from sqlmodel import select

from app.db import session_scope
from app.engine import history, postmortem
from app.models import MemoryProposal, PastIncident, ProposalStatus
from tests.test_agent import Script, ask, calls, sse, text
from tests.test_api import _client, _login


async def _incident(title: str) -> PastIncident:
    from app.ingestion.smb_watcher import SAMPLE_DOCS, LocalSource, index_once

    async with session_scope() as s:
        await index_once(s, LocalSource(SAMPLE_DOCS))  # the runbooks
        await history.seed_demo(s)
        rows = (await s.exec(select(PastIncident).where(PastIncident.title == title)
                             .order_by(PastIncident.resolved_at.desc()))).all()  # type: ignore[attr-defined]
        return rows[0]


async def test_template_draft_holds_only_recorded_facts():
    r = await _incident("VS vs-payments DOWN")
    async with session_scope() as s:
        f = await postmortem.facts(s, r.id)
        md = postmortem.template(f)
    assert f["duration_min"] == 22 and f["team_resolution"].startswith("Payments pool member")
    for section in ("## Summary", "## Impact", "## Timeline", "## Root cause", "## Contributing factors",
                    "## Action items"):
        assert section in md
    assert "Per the team: Payments pool member" in md and "| Time | Event |" in md


async def test_repeats_and_runbook_are_linked():
    r = await _incident("[DC1] F0532 interface-physical-down")
    async with session_scope() as s:
        f = await postmortem.facts(s, r.id)
    assert any(x["times"] >= 1 for x in f["repeats"])  # leaf-101 eth1/49 kept coming back
    assert any("RB-NET-02" in rb["path"] for rb in f["runbooks"])
    assert "Find why it keeps coming back" in postmortem.template(f)


def test_api_stage_refresh_and_related():
    import asyncio

    r = asyncio.run(_incident("[DC1] F0532 interface-physical-down"))
    with _client() as c:
        eng, adm = _login(c), _login(c, "admin.vivien")
        assert c.post("/api/history/999999/postmortem", headers=eng).status_code == 404
        one = c.post(f"/api/history/{r.id}/postmortem", headers=eng).json()
        two = c.post(f"/api/history/{r.id}/postmortem", headers=eng).json()
        p = one["proposal"]
        assert one["how"] == "template" and two["proposal"]["id"] == p["id"]  # refreshed, not duplicated
        assert f"incident:{r.id}" in p["tags"] and "source:postmortem" in p["tags"] and "kind:lesson" in p["tags"]
        assert p["content"].startswith("# Postmortem draft:") and p["status"] == "pending"
        rel = c.get(f"/api/history/{r.id}/related", headers=eng).json()
        assert rel["postmortems"][0]["id"] == p["id"] and rel["runbooks"] and rel["incident"]["incident_id"] == r.id
        assert c.post(f"/api/memory/proposals/{p['id']}/approve", headers=adm, json={}).status_code == 200
        learned = c.get("/api/knowledge/learned", headers=eng).json()
        item = next(i for i in learned["items"] if i["id"] == p["id"])
        assert item["kind"] == "lesson" and item["source"] == "postmortem"


@respx.mock
async def test_the_watcher_drafts_a_postmortem_on_request():
    r = await _incident("VS vs-payments DOWN")
    script = Script(sse(calls(("draft_incident_review", {"incident_id": r.id}))),
                    sse(text(f"Drafted the postmortem for incident #{r.id} [L1]; it is waiting for approval.")))
    _, events = await ask(script, f"write a postmortem for incident #{r.id}")
    cites = [c for e in events if e.get("type") == "citations" for c in e["citations"]]
    assert any(c["title"].startswith(f"Postmortem draft for incident #{r.id}") for c in cites)
    async with session_scope() as s:
        rows = (await s.exec(select(MemoryProposal).where(MemoryProposal.status == ProposalStatus.pending))).all()
        assert any(f"incident:{r.id}" in (p.tags or []) for p in rows)
