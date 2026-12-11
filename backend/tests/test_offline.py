"""Air-gap guarantee: the main flows open no non-local network connection."""

import socket

import pytest
from fastapi.testclient import TestClient

from app.db import session_scope
from app.engine.nightly_audit import run_audit
from app.engine.reasoning import Reasoner, close_clients
from app.ingestion.smb_watcher import index_once


@pytest.fixture
def no_internet(monkeypatch):
    attempts = []
    real_connect = socket.socket.connect

    def guarded(self, addr):
        host = addr[0] if isinstance(addr, tuple) else addr
        if isinstance(host, str) and (host.startswith(("127.", "::1", "/")) or host == "localhost"):
            return real_connect(self, addr)
        attempts.append(addr)
        raise OSError(f"blocked outbound connection to {addr}")

    monkeypatch.setattr(socket.socket, "connect", guarded)
    real_gai = socket.getaddrinfo

    def gai(host, *a, **k):
        if host not in ("localhost", "127.0.0.1", "::1", None):
            attempts.append(host)
            raise socket.gaierror(f"blocked DNS lookup for {host}")
        return real_gai(host, *a, **k)

    monkeypatch.setattr(socket, "getaddrinfo", gai)
    yield attempts
    assert attempts == [], f"code tried to reach the network: {attempts}"


async def test_core_flows_offline(no_internet):
    async with session_scope() as s:
        await index_once(s)
        await run_audit(s)
        r = Reasoner(s)
        events = [e async for e in r.run("האם EPG_WEB יכול להגיע ל-EPG_DB דרך C_APP_TO_DB?")]
        await close_clients(r)
    assert events[-1]["type"] == "done"


def test_api_and_mcp_offline(no_internet):
    from app.main import app

    with TestClient(app) as c:
        tok = c.post("/api/auth/login", json={"username": "a", "password": "mamba"}).json()["token"]
        h = {"Authorization": f"Bearer {tok}"}
        assert c.get("/api/brain/status", headers=h).status_code == 200
        with c.stream("POST", "/api/chat", headers=h, json={"message": "is vs-payments ok?"}) as r:
            assert "event: done" in "".join(r.iter_text())
