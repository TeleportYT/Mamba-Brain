"""Saved investigations: private until saved, then a colleague can read, continue, pin, hand over and close."""

from __future__ import annotations

import respx
from fastapi.testclient import TestClient
from test_agent import URL, Script, sse, text
from test_attachments import SHOWTECH, _login

from app.config import LLMClient
from app.db import session_scope
from app.engine import cases as C
from app.engine.reasoning import Reasoner, close_clients
from app.main import app


def _ask(c, who, message, conv=None):
    import json

    with c.stream("POST", "/api/chat", headers=who, json={"message": message, "conversation_id": conv}) as r:
        assert r.status_code == 200, r.read()
        evs = [json.loads(x[5:]) for x in "".join(r.iter_text()).splitlines() if x.startswith("data:")]
    return next(e["conversation_id"] for e in evs if "conversation_id" in e), evs


def test_a_teammate_picks_up_an_investigation():
    with TestClient(app) as c:
        dana, noa, view, admin = (_login(c, n) for n in ("dana2", "noa2", "viewer2", "admin2"))
        conv, evs = _ask(c, dana, 'Investigate this critical alert from Avi and tell me what is wrong:\n'
                                  '"VS vs-shop-web is down"\nObject: vs-shop-web')
        assert c.post("/api/cases", headers=noa, json={"conversation_id": conv}).status_code == 403
        assert c.post("/api/cases", headers=view, json={"conversation_id": conv}).status_code == 403
        assert c.post("/api/cases", headers=dana, json={"conversation_id": "nothing"}).status_code == 404
        case = c.post("/api/cases", headers=dana, json={"conversation_id": conv}).json()
        cid, url = case["id"], f"/api/cases/{case['id']}"
        assert case["title"] == "VS vs-shop-web is down" and case["owner"] == "dana2"
        assert c.post("/api/cases", headers=dana, json={"conversation_id": conv}).json()["id"] == cid

        # everyone reads it; engineers continue it
        got = c.get(url, headers=noa).json()
        assert [t["role"] for t in got["turns"]] == ["user", "assistant"] and got["turns"][1]["citations"]
        assert c.get(url, headers=view).status_code == 200
        assert c.post("/api/chat", headers=view, json={"message": "x", "conversation_id": conv}).status_code == 403
        _ask(c, noa, "and the pool behind it?", conv)
        f = c.post("/api/attachments", headers=noa, params={"name": "leaf.txt", "conversation_id": conv},
                   content=SHOWTECH).json()
        assert c.get(f"/api/attachments/{f['id']}", headers=view).status_code == 200
        assert c.get(f"/api/attachments/{f['id']}/raw", headers=view).status_code == 403  # may hold secrets

        # evidence is copied from the saved answer, not from the browser
        turn = got["turns"][1]
        ref = turn["citations"][0]
        pin = c.post(url + "/items", headers=noa, json={"turn_id": turn["id"], "ref": ref["ref"], "text": "forged"})
        assert pin.json()["text"] == ref["body"] and pin.json()["title"] == ref["title"]
        assert c.post(url + "/items", headers=dana, json={"turn_id": turn["id"], "ref": ref["ref"]}
                      ).json()["id"] == pin.json()["id"]
        assert c.post(url + "/items", headers=noa, json={"turn_id": turn["id"], "ref": "L99"}).status_code == 404
        note = c.post(url + "/items", headers=noa, json={"text": "server team replaced the NIC at 10:40"}).json()
        assert c.delete(f"{url}/items/{note['id']}", headers=dana).status_code == 403

        # hand over, conclude, close
        assert c.patch(url, headers=dana, json={"owner": "noa2"}).json()["owner"] == "noa2"
        assert c.patch(url, headers=noa, json={"status": "closed"}).status_code == 422
        assert c.patch(url, headers=noa, json={"conclusion": "Bad NIC on web-1.", "conclusion_was": ""}).is_success
        clash = c.patch(url, headers=dana, json={"conclusion": "Other", "conclusion_was": ""})
        assert clash.status_code == 409 and "colleague changed" in clash.text
        done = c.patch(url, headers=noa, json={"status": "closed", "teach": True}).json()
        assert done["closed_by"] == "noa2" and done["proposal_id"]
        prop = next(p for p in c.get("/api/memory/proposals", headers=admin).json() if p["id"] == done["proposal_id"])
        assert "Bad NIC" in prop["content"] and "kind:lesson" in prop["tags"] and f"case:{cid}" in prop["tags"]
        shut = c.post("/api/chat", headers=noa, json={"message": "more", "conversation_id": conv})
        assert shut.status_code == 403 and "reopen" in shut.text
        assert c.patch(url, headers=noa, json={"title": "x"}).status_code == 409
        assert c.post(url + "/items", headers=noa, json={"text": "late"}).status_code == 409

        def ids(**q):
            return [x["id"] for x in c.get("/api/cases", headers=noa, params=q).json()["cases"]]
        assert cid not in ids() and cid in ids(status="closed", mine=True) and cid in ids(status="all", q="pool behind")
        assert cid not in ids(status="all", q="100%_nothing")
        assert c.patch(url, headers=noa, json={"status": "open"}).json()["closed_at"] is None
        assert c.delete(url, headers=dana).status_code == 403  # colleagues worked in it
        assert c.delete(url, headers=admin).status_code == 200


def test_saving_can_be_undone_while_alone():
    with TestClient(app) as c:
        dana, noa = _login(c, "dana3"), _login(c, "noa3")
        conv, _ = _ask(c, dana, "is vs-payments ok?")
        cid = c.post("/api/cases", headers=dana, json={"conversation_id": conv}).json()["id"]
        assert c.delete(f"/api/cases/{cid}", headers=noa).status_code == 403
        assert c.delete(f"/api/cases/{cid}", headers=dana).status_code == 200
        assert c.post("/api/chat", headers=noa, json={"message": "x", "conversation_id": conv}).status_code == 403
        _ask(c, dana, "still mine", conv)
        assert c.post("/api/cases", headers=dana, json={}).status_code == 422
        empty = c.post("/api/cases", headers=dana, json={"title": "Slow backups"}).json()
        _ask(c, noa, "what do we know?", empty["conversation_id"])


@respx.mock
async def test_the_watcher_knows_what_the_team_recorded():
    from app.models import Case, CaseItem

    script = Script(sse(text("ok")))
    respx.post(URL).mock(side_effect=script)
    async with session_scope() as s:
        case = Case(conversation_id="conv-brief", title="Slow backups", summary="since Sunday", owner="dana",
                    created_by="dana")
        s.add(case)
        await s.flush()
        s.add(CaseItem(case_id=case.id, text="the backup password is hunter22x", created_by="noa"))
        s.add(CaseItem(case_id=case.id, text="x" * 20_000, created_by="noa"))
        await s.commit()
        r = Reasoner(s)
        r.conversation_id = "conv-brief"
        r.llm = LLMClient(provider="openai_compat", base_url="http://llm:8000/v1", model="m")
        [e async for e in r.run("where are we?")]
        await close_clients(r)
    context = script.bodies[0]["messages"][1]["content"]
    assert "Slow backups" in context and "since Sunday" in context and "Note by noa" in context
    assert "hunter22x" not in context and len(context) <= C.BRIEF_CHARS + 200
    assert not any(t["function"]["name"] == "read_attachment" for t in script.bodies[0]["tools"])


def test_titles():
    assert C.default_title("") == "Investigation"
    assert C.default_title("why is DC2 slow?\nmore") == "why is DC2 slow?"
    assert len(C.default_title("word " * 60)) <= 120
