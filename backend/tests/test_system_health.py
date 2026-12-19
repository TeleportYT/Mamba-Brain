"""Health page, search-model tracking and the restart/unseal setup (0.3.2 reliability work)."""

import re
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlmodel import select

from app.api import system
from app.db import session_scope
from app.ingestion import embedder as emb_mod
from app.main import app
from app.models import DocChunk, Document, JobRun, WatcherJob

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fresh():
    system._cache = None
    yield
    system._cache = None


def _login(c, user="admin"):
    r = c.post("/api/auth/login", json={"username": user, "password": "mamba"})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _rows(body, name=None, group=None):
    return [r for r in body["rows"] if (name is None or r["name"] == name) and (group is None or r["group"] == group)]


def test_health_page_reports_every_part():
    with TestClient(app) as c:
        assert c.get("/api/system/health").status_code == 401
        body = c.get("/api/system/health", headers=_login(c, "viewer")).json()
    names = {r["name"] for r in body["rows"]}
    assert {"Vault (OpenBao)", "Database", "Redis", "Scheduler (worker)", "AI API", "Search model", "Disk",
            "Demo mode"} <= names
    assert body["status"] in ("ok", "warn", "fail")
    assert _rows(body, "Demo mode")[0]["status"] == "warn"
    assert _rows(body, "Database")[0]["status"] == "ok"


def test_only_admins_start_the_full_selfcheck():
    with TestClient(app) as c:
        assert c.post("/api/system/selfcheck", headers=_login(c, "viewer")).status_code == 403


@respx.mock
async def test_sealed_vault_is_red_with_the_fix(monkeypatch):
    class Sec:
        addr, available, approle_dir = "http://bao:8200", True, "/run/x"

    monkeypatch.setattr(system, "get_secrets", lambda: Sec())
    respx.get("http://bao:8200/v1/sys/seal-status").mock(
        return_value=httpx.Response(200, json={"initialized": True, "sealed": True}))
    r = await system.check_vault()
    assert r["status"] == "fail" and "sealed" in r["detail"] and "docker compose up -d" in r["hint"]
    respx.get("http://bao:8200/v1/sys/seal-status").mock(
        return_value=httpx.Response(200, json={"initialized": True, "sealed": False, "version": "2.4.1"}))
    assert (await system.check_vault())["status"] == "ok"


async def test_unreachable_site_shows_on_the_health_page():
    async with session_scope() as s:
        from datetime import UTC, datetime

        job = await s.get(WatcherJob, "aci_critical") or WatcherJob(id="aci_critical")
        job.enabled, job.last_run, job.last_status = True, datetime.now(UTC), "ok: 3 active ACI faults"
        s.add(job)
        s.add(JobRun(job_id="aci_critical", status="ok", findings=[
            {"change": "unreachable", "site": "DC2", "detail": "ConnectTimeout"}]))
        await s.commit()
    rows = await system.check_sources()
    dc2 = [r for r in rows if r["name"] == "ACI faults: DC2"]
    assert dc2 and dc2[0]["status"] == "fail" and "ConnectTimeout" in dc2[0]["detail"]


# ------------------------------------------------------------ search model -- #
async def _one_doc(path: str) -> Document:
    from app.ingestion.parsers import ParsedDoc, Section

    async with session_scope() as s:
        d = Document(path=path, sha256="x", doc_type="txt", title="Embedder check")
        await emb_mod.upsert_document(s, d, ParsedDoc(title="Embedder check", doc_type="txt", sections=[
            Section(text="BGP peer 10.1.1.1 on border leaf 201 flaps after the contract change")]))
        return d


async def test_documents_record_their_embedder_and_stale_ones_are_reembedded():
    d = await _one_doc("t://embedder-reembed.txt")
    async with session_scope() as s:
        row = await s.get(Document, d.id)
        assert row.embedder == "hash"
        chunk = (await s.exec(select(DocChunk).where(DocChunk.document_id == d.id))).first()
        good = list(chunk.embedding)
        # as if made by another model before 0.3.2 (embedder unknown, different vectors)
        row.embedder = ""
        chunk.embedding = [0.0] * len(good)
        s.add(row)
        s.add(chunk)
        await s.commit()
        out = await emb_mod.reembed_stale(s)
        assert out["documents"] >= 1
        await s.refresh(row)
        await s.refresh(chunk)
        assert row.embedder == "hash"
        assert chunk.embedding == pytest.approx(good)


async def test_a_fallback_never_overwrites_good_vectors(monkeypatch):
    """bge-m3 configured but it failed to load here: nothing is re-embedded, and the page is red."""
    from app.config import get_settings

    d = await _one_doc("t://embedder-fallback.txt")
    async with session_scope() as s:
        row = await s.get(Document, d.id)
        row.embedder = "bge-m3"
        s.add(row)
        await s.commit()
    monkeypatch.setattr(get_settings(), "embedder", "bge-m3")
    monkeypatch.setattr(get_settings(), "embedder_path", "/nonexistent/bge-m3")
    emb_mod.get_embedder.cache_clear()
    try:
        assert emb_mod.get_embedder().name == "hash" and emb_mod.FALLBACK_REASON
        async with session_scope() as s:
            assert (await emb_mod.reembed_stale(s))["documents"] == 0
            assert (await s.get(Document, d.id)).embedder == "bge-m3"
        rows = await system.check_search_model()
        assert rows[0]["status"] == "fail" and "did not load" in rows[0]["detail"]
    finally:
        emb_mod.get_embedder.cache_clear()
        emb_mod.FALLBACK_REASON = ""


# -------------------------------------------------------- restart / unseal -- #
def test_every_long_running_service_restarts_after_a_reboot():
    import yaml

    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    for name in ("openbao", "openbao-unseal", "postgres", "redis", "backend", "worker", "frontend", "proxy"):
        assert services[name].get("restart") == "unless-stopped", name
    assert services["openbao-init"]["restart"] == "no"  # one-shot
    unseal = services["openbao-unseal"]
    assert "bao-keys:/keys:ro" in unseal["volumes"]


def test_unseal_loop_reads_the_key_openbao_init_writes():
    loop = (ROOT / "openbao" / "unseal-loop.sh").read_text()
    init = (ROOT / "openbao" / "bootstrap.sh").read_text()
    assert "KEYS=/keys/init.txt" in loop and "KEYS=/keys/init.txt" in init
    assert re.search(r"/Unseal Key 1/", loop) and re.search(r"/Unseal Key 1/", init)
    assert '"sealed": true' in loop and "operator unseal" in loop


def test_backup_row_reads_the_backup_services_status(tmp_path, monkeypatch):
    import json
    from datetime import UTC, datetime, timedelta

    f = tmp_path / "backup.json"
    monkeypatch.setattr(system, "BACKUP_STATUS", str(f))
    assert system.check_backup()["status"] == "off"  # demo mode, no backup service
    f.write_text(json.dumps({"scheduled": True, "next": "2026-12-20T01:30:00Z", "keep": 7, "time": "03:30"}))
    assert system.check_backup()["status"] == "warn"
    now = datetime.now(UTC)
    ok = {"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": True, "error": "", "dir": "backups/mamba-auto-x",
          "size_mb": 42, "took_s": 9, "next": "", "keep": 7, "time": "03:30"}
    f.write_text(json.dumps(ok))
    r = system.check_backup()
    assert r["status"] == "ok" and "42 MB" in r["detail"]
    f.write_text(json.dumps(ok | {"at": (now - timedelta(hours=40)).strftime("%Y-%m-%dT%H:%M:%SZ")}))
    assert system.check_backup()["status"] == "warn"
    f.write_text(json.dumps(ok | {"ok": False, "error": "database dump failed: x"}))
    r = system.check_backup()
    assert r["status"] == "fail" and "database dump failed" in r["detail"]
    f.write_text(json.dumps({"disabled": True, "time": "off"}))
    assert system.check_backup()["status"] == "off"


def test_backup_service_is_wired_and_restore_takes_scheduled_backups():
    import yaml

    dc = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    b = dc["services"]["backup"]
    assert b["image"] == dc["services"]["postgres"]["image"]  # no extra image to import
    mounts = " ".join(b["volumes"])
    for v in ("bao-data", "bao-keys", "approle", "pg-secret", "backup-status:/status", "./backups:/backups"):
        assert v in mounts
    assert "backup-status:/run/mamba-backup:ro" in dc["x-backend-volumes"]
    assert "backup-status" in dc["volumes"]
    restore = (ROOT / "offline" / "restore.sh").read_text()
    assert "vol-pg-data.tgz" in restore and "pg_restore" in restore
    loop = (ROOT / "offline" / "backup-loop.sh").read_text()
    assert "mamba-auto-" in loop and "chmod 644" in loop
