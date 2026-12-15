"""Fixes from the v0.3.1 on-prem handoff list (F1, F2, F6, F11, Grafana basic auth)."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.connectors.aci_apic import ApicSignatureAuth
from app.connectors.avi_lb import AviClient
from app.connectors.readonly import ReadOnlyClient
from app.ingestion import smb_watcher
from app.ingestion.smb_watcher import FileInfo, IndexStats, SmbSource, _removal_protected


# F1: APIC verifies the signature over the URL-decoded path and query
def test_apic_signature_covers_decoded_query():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    auth = ApicSignatureAuth("mamba-ro", "mamba", pem)
    req = httpx.Request("GET", "https://apic/api/class/faultInst.json",
                        params={"query-target-filter": 'eq(faultInst.severity,"critical")'})
    assert b"%22" in req.url.raw_path  # quotes are percent-encoded on the wire
    signed = next(auth.auth_flow(req))
    cookie = dict(p.split("=", 1) for p in signed.headers["Cookie"].split("; "))
    sig = base64.b64decode(cookie["APIC-Request-Signature"])
    expected = b'GET/api/class/faultInst.json?query-target-filter=eq(faultInst.severity,"critical")'
    key.public_key().verify(sig, expected, padding.PKCS1v15(), hashes.SHA256())


# F6: Avi 22.1.x pool-inventory has no server list; members come from /api/pool
async def test_avi_pool_members_from_pool_objects():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/pool-inventory":
            return httpx.Response(200, json={"count": 2, "results": [
                {"uuid": "p1", "config": {"name": "web"},
                 "runtime": {"oper_status": {"state": "OPER_UP"}, "num_servers_up": 3}},
                {"uuid": "p2", "config": {"name": "empty"}, "runtime": {"oper_status": {"state": "OPER_DOWN"}}}]})
        if req.url.path == "/api/pool":
            assert req.url.params["fields"] == "uuid,name,servers"
            return httpx.Response(200, json={"count": 1, "results": [
                {"uuid": "p1", "name": "web", "servers": [
                    {"ip": {"addr": f"10.0.0.{i}"}, "enabled": True} for i in range(3)]}]})
        return httpx.Response(404)

    c = AviClient(ReadOnlyClient("avi", "https://avi", transport=httpx.MockTransport(handler)))
    pools = {p.name: p for p in await c.pools()}
    await c.aclose()
    assert (pools["web"].members_enabled, pools["web"].servers_up, len(pools["web"].members)) == (3, 3, 3)
    assert pools["empty"].members_enabled == 0


# Grafana: token or username+password; nothing stored = quiet skip
def test_grafana_auth_header_shapes():
    from app.connectors.grafana import CredentialsPending, auth_header

    assert auth_header({"token": "abc"}) == "Bearer abc"
    assert auth_header({"username": "u", "password": "p"}) == "Basic " + base64.b64encode(b"u:p").decode()
    with pytest.raises(CredentialsPending):
        auth_header({})
    with pytest.raises(CredentialsPending):
        auth_header({"username": "u", "password": ""})


async def test_grafana_job_skips_quietly_without_login(monkeypatch):
    from app import jobs
    from app.connectors.grafana import CredentialsPending, GrafanaClient

    def pending():
        raise CredentialsPending("no Grafana login in OpenBao secret/mamba/grafana")

    monkeypatch.setattr(GrafanaClient, "from_settings", staticmethod(pending))
    assert (await jobs.grafana_critical()).startswith("Skipped: no Grafana login")


# F2 + F11: SMB source
@dataclass
class _Entry:
    path: str
    name: str
    dir: bool

    def is_dir(self):
        return self.dir

    def stat(self):
        return type("S", (), {"st_size": 1, "st_mtime": 0})()


class _FakeSmb:
    def __init__(self, tree: dict[str, list[str]], broken: set[str]):
        self.tree, self.broken = tree, broken

    def scandir(self, d):
        if d in self.broken or d not in self.tree:
            raise OSError(f"STATUS_ACCESS_DENIED {d}")
        return [_Entry(f"{d}\\{n.rstrip('/')}", n.rstrip("/"), n.endswith("/")) for n in self.tree[d]]


def _source(tree, broken=(), roots=()):
    src = object.__new__(SmbSource)
    src._smb = _FakeSmb(tree, set(broken))
    src.base, src.roots = r"\\fs\docs", list(roots)
    src.enumerated, src.failed, src.failed_scans = set(), set(), 0
    return src


B = r"\\fs\docs"
TREE = {B: ["a/", "b/", "top.md"], B + r"\a": ["one.md", "deep/"], B + r"\a\deep": ["two.md"],
        B + r"\b": ["three.md"]}


def test_smb_dfs_referral_targets_get_credentials(monkeypatch):
    import smbclient

    calls = {}
    monkeypatch.setattr(smbclient, "register_session", lambda *a, **k: None)
    monkeypatch.setattr(smbclient.ClientConfig, "set", lambda self, **k: calls.update(k))
    SmbSource("fs", "docs", [], "DOM\\svc", "pw")
    assert calls == {"username": "DOM\\svc", "password": "pw"}


def test_smb_covers_clean_walk():
    src = _source(TREE)
    assert {f.path for f in src.walk()} == {B + r"\top.md", B + r"\a\one.md", B + r"\a\deep\two.md",
                                            B + r"\b\three.md"}
    assert src.covers(B + r"\a\gone.md")           # parent listed: really gone
    assert src.covers(B + r"\removed\x.md")         # whole folder gone: root was listed
    assert src.covers(B + r"\A\DEEP\gone.md")      # SMB paths are case-insensitive
    assert not src.covers(r"\\other\share\x.md")


def test_smb_failed_folder_protects_its_subtree():
    src = _source(TREE, broken={B + r"\a"})
    list(src.walk())
    assert src.failed_scans == 1
    assert not src.covers(B + r"\a\one.md")
    assert not src.covers(B + r"\a\deep\two.md")   # never reached
    assert src.covers(B + r"\b\gone.md")


def test_smb_failed_share_root_protects_everything():
    src = _source(TREE, broken={B})
    assert list(src.walk()) == []
    assert not src.covers(B + r"\top.md")
    assert not src.covers(B + r"\a\one.md")


def test_smb_configured_roots_keep_docs_outside_them():
    src = _source(TREE, roots=["a"])
    list(src.walk())
    assert src.covers(B + r"\a\gone.md")
    assert not src.covers(B + r"\top.md")          # share root itself was not listed


def test_removal_protected_multisource(tmp_path):
    from app.ingestion.smb_watcher import LocalSource, MultiSource

    src = _source(TREE, broken={B + r"\a"})
    multi = MultiSource([src, LocalSource(tmp_path)])
    list(multi.walk())
    assert _removal_protected(multi, B + r"\a\one.md")
    assert not _removal_protected(multi, B + r"\b\gone.md")
    assert not _removal_protected(multi, str(tmp_path / "gone.md"))


async def test_index_once_keeps_docs_under_failed_folder(monkeypatch):
    from sqlmodel import select

    from app.db import session_scope
    from app.models import Document

    now = datetime.now(UTC)
    paths = [B + r"\a\one.md", B + r"\b\three.md", B + r"\b\gone.md"]
    async with session_scope() as s:
        for p in paths:
            s.add(Document(path=p, sha256="x", doc_type="md", size_bytes=1, mtime=now))
        await s.commit()

    from app.ingestion.smb_watcher import SAMPLE_DOCS, LocalSource, MultiSource

    src = _source(TREE, broken={B + r"\a"})
    src.read = lambda p: b"# doc\nhello"  # type: ignore[method-assign]
    async with session_scope() as s:  # sample docs ride along so other tests keep their index
        stats: IndexStats = await smb_watcher.index_once(s, MultiSource([src, LocalSource(SAMPLE_DOCS)]))
        left = {d.path for d in (await s.exec(select(Document))).all()}
    assert stats.protected == 1
    assert B + r"\a\one.md" in left and B + r"\b\gone.md" not in left
    async with session_scope() as s:  # clean up for other tests
        for d in (await s.exec(select(Document).where(Document.path.startswith(B)))).all():  # type: ignore[union-attr]
            await s.delete(d)
        await s.commit()


def test_fileinfo_shape():  # guards the fake against drift in FileInfo
    assert FileInfo("x", 1, datetime.now(UTC)).size == 1


# F4 / F9: settings
def test_settings_strip_inline_comments_and_add_v1(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("MAMBA_LLM_MODEL", "glm      # LiteLLM alias")
    monkeypatch.setenv("MAMBA_LLM_FAST_MODEL", "     # optional")
    monkeypatch.setenv("MAMBA_SMB_SHARE", '"docs # not a comment"')
    monkeypatch.setenv("MAMBA_LLM_BASE_URL", "https://ai.dc.local/   # gateway")
    s = Settings(_env_file=None)
    assert (s.llm_model, s.llm_fast_model, s.llm_base_url) == ("glm", "", "https://ai.dc.local/v1")
    assert "#" in s.smb_share  # quoted values are left alone
    monkeypatch.setenv("MAMBA_LLM_BASE_URL", "https://gw.dc.local/openai/v1")
    assert Settings(_env_file=None).llm_base_url == "https://gw.dc.local/openai/v1"


# F8: bao-put refuses an empty @file
def test_bao_put_refuses_empty_file(tmp_path):
    import subprocess
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / "offline" / "bao-put.sh"
    empty = tmp_path / "empty.key"
    empty.write_text("\n")
    r = subprocess.run(["bash", str(script), "apic", f"private_key_pem=@{empty}"], capture_output=True, text=True)
    assert r.returncode == 2 and "empty" in r.stderr
    r = subprocess.run(["bash", str(script), "avi", "password="], capture_output=True, text=True)
    assert r.returncode == 2 and "empty value" in r.stderr
