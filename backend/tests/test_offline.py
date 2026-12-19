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


def test_every_env_example_setting_reaches_the_containers():
    """A setting in .env.example that docker-compose.yml doesn't pass on is silently ignored on-prem."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    example = (root / ".env.example").read_text()
    compose = (root / "docker-compose.yml").read_text()
    names = set(re.findall(r"^#?\s*(MAMBA_[A-Z0-9_]+)=", example, re.M))
    host_only = {"MAMBA_HTTPS_PORT", "MAMBA_HTTP_PORT", "MAMBA_VERSION", "MAMBA_HOSTNAME"}
    missing = sorted(n for n in names - host_only if n not in compose)
    assert not missing, f"in .env.example but not passed by docker-compose.yml: {missing}"


def test_every_setting_reaches_the_containers():
    """Every MAMBA_* setting is passed by docker-compose.yml, or listed here with the reason it isn't.

    v0.3.1 shipped with MAMBA_CRITICAL_POLL_SECONDS, MAMBA_SMB_INDEX_MINUTES and others documented as .env
    settings that compose never passed on, so changing them on-prem did nothing."""
    from pathlib import Path

    from app.config import Settings
    compose = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text()
    not_passed = {
        "postgres_port", "database_url",  # internal wiring
        "embedding_dim",  # fixed by the model and the DB column; changing it needs a re-index
        "integrations_dir", "mcp_servers_dir", "skills_dirs", "knowledge_pack_dir", "import_dir",
        "glossary_file", "tac_sanitize_file",  # container paths (the host side is a compose volume)
        "integrations_sim", "seed_demo_history",  # dev and CI only
    }
    missing = sorted(f"MAMBA_{n.upper()}" for n in Settings.model_fields
                     if n not in not_passed and f"MAMBA_{n.upper()}:" not in compose)
    assert not missing, f"not passed by docker-compose.yml (add them, or to not_passed with a reason): {missing}"


def test_compose_defaults_are_production_safe():
    """H5: a line missing from .env must never fall back to demo mode, the stub LLM, the hash embedder or a
    made-up host that then fails as a DNS error."""
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text()
    assert "dc.local" not in compose and "corp.local" not in compose
    assert "${MAMBA_DEMO_MODE:-true}" not in compose
    assert "${MAMBA_LLM_PROVIDER:-openai_compat}" in compose
    assert "${MAMBA_EMBEDDER:-bge-m3}" in compose
    assert not re.search(r"MAMBA_LDAP_(ADMIN|ENGINEER)_GROUP:-Mamba", compose)
    example = (Path(__file__).resolve().parents[2] / ".env.example").read_text()
    assert re.search(r"^MAMBA_DEMO_MODE=false", example, re.M)


def test_empty_hosts_mean_not_configured(monkeypatch):
    from app import sites
    from app.config import get_settings

    monkeypatch.setenv("MAMBA_DEMO_MODE", "false")
    for k in ("MAMBA_APIC_URL", "MAMBA_APIC_SITES", "MAMBA_AVI_URL", "MAMBA_AVI_SITES"):
        monkeypatch.setenv(k, "")
    get_settings.cache_clear()
    try:
        assert sites.env_sites() == []
    finally:
        get_settings.cache_clear()
