import json
import re

from tests.test_api import _client, _login


def _ask(c, h, q="Is EPG_WEB allowed to reach EPG_DB?"):
    with c.stream("POST", "/api/chat", headers=h, json={"message": q}) as r:
        body = "".join(r.iter_text())
    saved = re.search(r"event: saved\r?\ndata: (.+)", body)
    assert saved, body[-400:]
    return json.loads(saved.group(1))["turn_id"]


def test_rate_answers_and_stage_correction():
    with _client() as c:
        eng, other, adm = _login(c), _login(c, "engineer.b"), _login(c, "admin.vivien")
        q = "Which spine in DC2 has the PSU fault?"
        turn = _ask(c, eng, q)
        url = f"/api/chat/turns/{turn}/feedback"

        assert c.post(url, headers=other, json={"rating": "up"}).status_code == 403
        assert c.post(url, headers=eng, json={"rating": "down", "reason": "nonsense"}).status_code == 400
        assert c.post(url, headers=eng, json={"rating": "down", "correction": "too short"}).status_code == 400
        assert c.post(url, headers=eng, json={"rating": "up", "correction": "x" * 30}).status_code == 400

        r = c.post(url, headers=eng, json={"rating": "up"}).json()
        assert r["feedback"]["rating"] == 1 and not r["correction_staged"]
        assert r["feedback"]["question"] == q

        fix = "The PSU fault is on dc2-spine-2 (node-1202), PSU 2, since this morning."
        r = c.post(url, headers=eng, json={"rating": "down", "reason": "wrong_fact", "correction": fix}).json()
        fb = r["feedback"]
        assert r["correction_staged"] and fb["rating"] == -1 and fb["reason"] == "wrong_fact"
        pid = fb["proposal_id"]
        pending = c.get("/api/memory/proposals", headers=adm).json()
        mine = next(p for p in pending if p["id"] == pid)
        assert fix in mine["content"] and q in mine["content"] and "correction" in mine["tags"]

        # editing the correction while still pending updates the same proposal (no duplicates)
        body = {"rating": "down", "reason": "wrong_fact", "correction": fix + " Check PSU 2."}
        r = c.post(url, headers=eng, json=body)
        assert r.json()["feedback"]["proposal_id"] == pid
        assert sum(p["id"] == pid for p in c.get("/api/memory/proposals", headers=adm).json()) == 1

        # approval indexes it as team knowledge, like any memory proposal
        assert c.post(f"/api/memory/proposals/{pid}/approve", headers=adm).json()["status"] == "approved"

        assert c.get("/api/feedback", headers=eng).status_code == 403
        rows = c.get("/api/feedback", headers=adm).json()
        assert any(x["turn_id"] == turn and x["rating"] == -1 for x in rows)

        s = c.get("/api/feedback/summary", headers=eng).json()
        assert s["down"] >= 1 and s["reasons"].get("wrong_fact", 0) >= 1 and s["corrections"] >= 1
        assert s["by_tool"], s
        assert c.get("/api/brain/status", headers=eng).json()["feedback_7d"]["down"] >= 1

        draft = c.get("/api/feedback/eval-draft", headers=adm).json()
        case = next(x for x in draft["questions"] if x["q"] == q)
        assert case["facts"] == [] and "dc2-spine-2" in case["note"]


def test_feedback_only_on_answers():
    with _client() as c:
        eng = _login(c)
        turn = _ask(c, eng)
        assert c.post(f"/api/chat/turns/{turn - 1}/feedback", headers=eng, json={"rating": "up"}).status_code == 404
        assert c.post("/api/chat/turns/999999/feedback", headers=eng, json={"rating": "up"}).status_code == 404
