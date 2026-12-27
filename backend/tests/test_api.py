import hashlib
import hmac
import json
import time

from fastapi.testclient import TestClient

from app.connectors.grafana import verify_webhook
from app.main import app


def _client():
    return TestClient(app)


def _login(c, user="engineer"):
    r = c.post("/api/auth/login", json={"username": user, "password": "mamba"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_auth_required_and_login():
    with _client() as c:
        assert c.get("/api/alerts").status_code == 401
        assert c.post("/api/auth/login", json={"username": "x", "password": "nope"}).status_code == 401
        h = _login(c)
        assert c.get("/api/auth/me", headers=h).json()["role"] == "engineer"


def test_engineer_cannot_approve_memory_admin_can():
    with _client() as c:
        eng, adm = _login(c), _login(c, "admin.vivien")
        p = c.post("/api/memory/proposals", headers=eng,
                   json={"content": "border-leaf-201/202 must stay paired for return traffic", "tags": ["aci"]}).json()
        assert c.post(f"/api/memory/proposals/{p['id']}/approve", headers=eng).status_code == 403
        r = c.post(f"/api/memory/proposals/{p['id']}/approve", headers=adm)
        assert r.status_code == 200 and r.json()["status"] == "approved"


def test_chat_streams():
    with _client() as c:
        h = _login(c)
        with c.stream("POST", "/api/chat", headers=h, json={"message": "Is EPG_WEB allowed to reach EPG_DB?"}) as r:
            body = "".join(r.iter_text())
        assert "event: trace" in body and "event: citations" in body and "event: done" in body


def test_grafana_webhook_hmac():
    secret, body = "s3cret", json.dumps({"alerts": []}).encode()
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), ts.encode() + b":" + body, hashlib.sha256).hexdigest()
    assert verify_webhook(body, {"X-Grafana-Alerting-Signature": sig,
                                 "X-Grafana-Alerting-Signature-Timestamp": ts}, secret)
    assert not verify_webhook(body, {"X-Grafana-Alerting-Signature": "00"}, secret)
    assert not verify_webhook(body, {"X-Grafana-Alerting-Signature": sig,
                                     "X-Grafana-Alerting-Signature-Timestamp": str(int(ts) - 3600)}, secret)


def test_grafana_webhook_endpoint():
    payload = {"alerts": [{"status": "firing", "fingerprint": "wh1", "startsAt": "2020-01-01T00:00:00Z",
                           "labels": {"alertname": "Spine down", "severity": "critical", "device": "spine-201"},
                           "annotations": {"summary": "spine-201 unreachable"}}]}
    with _client() as c:
        r = c.post("/api/webhooks/grafana", json=payload)  # demo mode: unsigned accepted
        assert r.status_code == 200 and r.json()["verified"] == 1


def test_suggestion_actions_and_watchers():
    with _client() as c:
        h, adm = _login(c), _login(c, "admin")
        sugs = c.get("/api/suggestions", headers=h).json()["suggestions"]
        if sugs:
            r = c.post(f"/api/suggestions/{sugs[0]['id']}/investigate", headers=h)
            assert "prompt" in r.json()
        assert len(c.get("/api/watchers", headers=h).json()) == 9  # incl. environment_digest, insights, incidents, map
        assert c.patch("/api/watchers/smb_index", headers=h, json={"enabled": False}).status_code == 403
        assert c.patch("/api/watchers/smb_index", headers=adm, json={"enabled": True}).json()["enabled"] is True


def test_mcp_requires_token_and_lists_tools():
    with _client() as c:
        assert c.post("/mcp/", json={}).status_code == 401
        tok = c.post("/api/auth/mcp-token", headers=_login(c)).json()["token"]
        hdr = {"Authorization": f"Bearer {tok}", "Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}
        init = c.post("/mcp/", headers=hdr, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "pytest", "version": "0"}}})
        assert init.status_code == 200, init.text
        sid = init.headers.get("mcp-session-id")
        if sid:
            hdr["mcp-session-id"] = sid
        c.post("/mcp/", headers=hdr, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        r = c.post("/mcp/", headers=hdr, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert "ask_the_watcher" in r.text and "get_aci_contracts" in r.text and "stage_insight" in r.text


def test_brain_map():
    with _client() as c:
        h = _login(c)
        r = c.get("/api/brain/map", headers=h)
        assert r.status_code == 200
        m = r.json()
        assert {"documents", "points", "tools", "connectors", "total_chunks", "memory_approved"} <= m.keys()
        assert any(t["name"] == "search_team_docs" for t in m["tools"])
        assert all("://" not in x["host"] for x in m["connectors"])  # hosts only, never full URLs
        # every document says where it lives, so the map can group by folder instead of drawing each chunk
        for d in m["documents"]:
            assert isinstance(d["source"], str) and d["source"]
            assert isinstance(d["folders"], list)
            assert d["xyz"] is None or len(d["xyz"]) == 3
    with _client() as anon:  # fresh client: no session cookie
        assert anon.get("/api/brain/map").status_code == 401


def test_brain_map_places_documents_by_source_and_folder():
    from types import SimpleNamespace

    from app.api.brain_map import _layout, _placer
    from app.config import get_settings

    pack = get_settings().knowledge_pack_dir.rstrip("/")
    share = SimpleNamespace(name="NetEng share", kind="smb", server="files", share="Docs", include=[], exclude=[])
    place = _placer([share])
    assert place(r"\\files\Docs\ACI\DC1\leaf.docx", "docx") == ("NetEng share", ["ACI", "DC1"])
    assert place(r"\\FILES\docs\top.docx", "docx") == ("NetEng share", [])  # SMB paths compare without case
    assert place(f"{pack}/runbooks/bgp.md", "md") == ("Knowledge pack", ["runbooks"])
    assert place("anything", "memory") == ("Team memory", [])
    assert place("/elsewhere/Avi/pool.txt", "txt") == ("Other", ["Avi"])
    # documents land in the same space as the sampled chunks, scaled into [-1, 1]
    vecs = [[float((i * 7 + j) % 5) for j in range(8)] for i in range(10)]
    pts, docs = _layout(vecs, {1: vecs[0], 2: vecs[5]})
    assert len(pts) == 10 and set(docs) == {1, 2}
    assert all(-1 <= c <= 1 for p in [*pts, *docs.values()] for c in p)


def test_citation_opens_the_exact_passage():
    import asyncio

    from app.db import session_scope
    from app.ingestion.smb_watcher import index_once

    async def index():
        async with session_scope() as s:
            await index_once(s)

    asyncio.run(index())
    with _client() as c:
        h = _login(c)
        q = {"message": "What is our standard for BD ARP flooding?"}
        with c.stream("POST", "/api/chat", headers=h, json=q) as r:
            body = "".join(r.iter_text())
        cites = [x for line in body.splitlines() if line.startswith("data:") and '"citations"' in line
                 for x in json.loads(line[5:])["citations"]]
        doc = next(x for x in cites if x["kind"] == "doc" and x["source"].get("chunk_id"))
        r = c.get(f"/api/kb/chunks/{doc['source']['chunk_id']}?around=1", headers=h)
        assert r.status_code == 200
        p = r.json()
        assert p["chunk"]["id"] == doc["source"]["chunk_id"] and p["chunk"]["text"]
        assert doc["body"][:200] in p["chunk"]["text"]  # the cited text is this passage
        assert p["document"]["path"] == doc["source"]["path"] and p["document"]["title"]
        assert all(x["ordinal"] < p["chunk"]["ordinal"] for x in p["before"])
        assert all(x["ordinal"] > p["chunk"]["ordinal"] for x in p["after"])
        assert c.get("/api/kb/chunks/99999999", headers=h).status_code == 404


def test_login_failure_says_which_step():
    with _client() as c:
        r = c.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    assert r.status_code == 401 and "Sign-in failed: demo mode" in r.json()["detail"]
