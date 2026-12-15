"""Sites page: registry seeded from .env, per-site TLS (ca / pin / off), logins in OpenBao, several Avi sites."""

from __future__ import annotations

import asyncio
import datetime as dt
import socket
import ssl
import threading

import pytest
from fastapi.testclient import TestClient

from app import sites
from app.config import get_settings
from app.connectors.aci_apic import configured_sites
from app.main import app


def _login(c, user):
    r = c.post("/api/auth/login", json={"username": user, "password": "mamba"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _self_signed(cn: str = "APIC Web Server", dns: str | None = None):
    """(cert_pem, key_pem) like a factory-default APIC/Avi certificate: self-signed, name not matching."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = dt.datetime.now(dt.UTC)
    b = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
         .not_valid_after(now + dt.timedelta(days=365)))
    if dns:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False)
    cert = b.sign(key, hashes.SHA256())
    return (cert.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode())


class _TlsServer:
    """A tiny TLS server on 127.0.0.1 that completes handshakes (enough to test trust decisions)."""

    def __init__(self, tmp_path, cert_pem: str, key_pem: str):
        (tmp_path / "c.pem").write_text(cert_pem)
        (tmp_path / "k.pem").write_text(key_pem)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.settimeout(0.2)
        self.stop = False
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        while not self.stop:
            try:
                conn, _ = self.sock.accept()
            except (TimeoutError, OSError):
                continue
            try:
                with self.ctx.wrap_socket(conn, server_side=True) as s:
                    s.settimeout(1)
                    try:
                        s.recv(1)
                    except Exception:
                        pass
            except Exception:
                pass

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.port}"

    def close(self):
        self.stop = True
        self.sock.close()


# ------------------------------------------------------------------ .env ---- #
def test_env_sites_seed_values(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "demo_mode", False)
    monkeypatch.setattr(s, "apic_sites", "DC1=https://apic1.dc.local, DC2=https://apic2.dc.local")
    monkeypatch.setattr(s, "apic_verify_tls", False)
    monkeypatch.setattr(s, "avi_sites", "")
    monkeypatch.setattr(s, "avi_url", "https://avi.dc.local")
    got = sites.env_sites()
    assert [(x.kind, x.name, x.url, x.tls_mode) for x in got] == [
        ("apic", "DC1", "https://apic1.dc.local", "off"), ("apic", "DC2", "https://apic2.dc.local", "off"),
        ("avi", "main", "https://avi.dc.local", "ca")]
    monkeypatch.setattr(s, "avi_sites", "North=https://avi-n.dc.local,South=https://avi-s.dc.local")
    assert [x.name for x in sites.env_sites() if x.kind == "avi"] == ["North", "South"]


def test_seed_once_then_the_table_wins():
    from sqlmodel import delete

    from app.db import session_scope
    from app.models import AuditLog, Site

    async def go():
        async with session_scope() as sess:
            await sess.exec(delete(Site))
            await sess.exec(delete(AuditLog).where(AuditLog.action == sites.SEEDED))
            await sess.commit()
            assert await sites.refresh(sess) is None  # not seeded yet: .env fallback
            assert [x.name for x in sites.current("apic")] == ["DC1", "DC2"]
            assert await sites.seed_from_env(sess) == 3
            assert await sites.seed_from_env(sess) == 0
            rows = await sites.refresh(sess)
            assert {(x.kind, x.name) for x in rows} == {("apic", "DC1"), ("apic", "DC2"), ("avi", "main")}
            assert all(x.id for x in rows)
            await sess.exec(delete(Site))
            await sess.commit()
            assert await sites.refresh(sess) == []  # admin removed everything: no .env comeback
            assert sites.current("apic") == []
            assert await sites.seed_from_env(sess) == 0
            await sess.exec(delete(AuditLog).where(AuditLog.action == sites.SEEDED))  # leave a clean slate
            await sess.commit()

    asyncio.run(go())


# ------------------------------------------------------------------ API ---- #
def test_sites_page_admin_flow():
    with TestClient(app) as c:
        adm, eng = _login(c, "admin.vivien"), _login(c, "engineer.ron")
        o = c.get("/api/sites", headers=eng).json()
        assert o["can_edit"] is False and {s["name"] for s in o["sites"]} >= {"DC1", "DC2"}
        assert all(s["credentials"] is None for s in o["sites"])  # only admins see login status
        assert c.post("/api/sites", headers=eng, json={"kind": "apic", "name": "DC3", "url": "https://x"}
                      ).status_code == 403

        bad = [{"kind": "apic", "name": "bad name", "url": "https://x"},
               {"kind": "apic", "name": "DC3", "url": "http://x"},
               {"kind": "apic", "name": "DC3", "url": "https://x", "tls_mode": "pin"},
               {"kind": "nsx", "name": "DC3", "url": "https://x"}]
        for b in bad:
            assert c.post("/api/sites", headers=adm, json=b).status_code == 422, b
        assert c.post("/api/sites", headers=adm, json={"kind": "apic", "name": "dc1", "url": "https://x"}
                      ).status_code == 409  # names are unique per kind, case-insensitive

        pem, _ = _self_signed()
        r = c.post("/api/sites", headers=adm, json={"kind": "apic", "name": "DC3", "url": "https://apic3.dc.local/",
                                                    "tls_mode": "pin", "tls_cert_pem": pem})
        assert r.status_code == 200, r.text
        site = r.json()
        assert site["url"] == "https://apic3.dc.local" and site["cert"]["self_signed"] is True
        assert ("DC3", "https://apic3.dc.local") in configured_sites()  # live at once

        r = c.patch(f"/api/sites/{site['id']}", headers=adm, json={"enabled": False, "name": "DC3-old"})
        assert r.json()["enabled"] is False and r.json()["name"] == "DC3-old"
        assert "DC3-old" not in [x.name for x in sites.current("apic")]
        assert "DC3-old" in [x.name for x in sites.all_sites("apic")]

        avi = c.post("/api/sites", headers=adm, json={"kind": "avi", "name": "South", "url": "https://avi-s",
                                                      "options": {"tenant": "prod", "junk": "x"}}).json()
        assert avi["options"] == {"tenant": "prod"}
        t = c.post(f"/api/sites/{avi['id']}/test", headers=adm).json()  # demo: fixtures answer the read
        assert t["ok"] is True and t["steps"][-1]["step"] == "login + read"
        assert c.get("/api/sites", headers=adm).json()["sites"][0]["credentials"]["set"] is True

        assert c.put(f"/api/sites/{avi['id']}/credentials", headers=adm,
                     json={"username": "u", "password": "p"}).status_code == 409  # no OpenBao in demo
        for sid in (site["id"], avi["id"]):
            assert c.delete(f"/api/sites/{sid}", headers=adm).status_code == 200

    async def actions():
        from sqlmodel import select

        from app.db import session_scope
        from app.models import AuditLog

        async with session_scope() as sess:
            return {a for a in (await sess.exec(select(AuditLog.action))).all()}

    assert {"site.added", "site.changed", "site.tested", "site.removed"} <= asyncio.run(actions())


# ------------------------------------------------------------------ TLS ---- #
def test_pin_trusts_exactly_one_certificate(tmp_path):
    pem, key = _self_signed()
    other, _ = _self_signed("someone else")
    srv = _TlsServer(tmp_path, pem, key)
    try:
        fetched = asyncio.run(sites.fetch_certificate(srv.url))
        assert sites.cert_info(fetched)["sha256"] == sites.cert_info(pem)["sha256"]

        def handshake(site):
            sites._handshake_sync(site.url, sites._trust_context(site), 3)

        handshake(sites.SiteCfg("apic", "A", srv.url, "pin", pem))  # pinned: accepted, no hostname check
        with pytest.raises(ssl.SSLCertVerificationError):
            handshake(sites.SiteCfg("apic", "A", srv.url, "pin", other))  # a different cert: refused
        with pytest.raises(ssl.SSLCertVerificationError):
            handshake(sites.SiteCfg("apic", "A", srv.url, "ca"))  # not in the CA bundle: refused
        assert sites.verify(sites.SiteCfg("apic", "A", srv.url, "off")) is False
        with pytest.raises(ValueError):
            sites.verify(sites.SiteCfg("apic", "A", srv.url, "pin", ""))
    finally:
        srv.close()


def test_test_reports_changed_certificate(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "demo_mode", False)
    pem, key = _self_signed()
    old, _ = _self_signed()
    srv = _TlsServer(tmp_path, pem, key)
    try:
        res = asyncio.run(sites.test_site(sites.SiteCfg("avi", "X", srv.url, "pin", old)))
        assert res["ok"] is False
        assert [s["step"] for s in res["steps"]] == ["connect", "tls"]
        assert "changed since it was pinned" in res["steps"][-1]["detail"]
        res = asyncio.run(sites.test_site(sites.SiteCfg("avi", "X", srv.url, "ca")))
        assert "not trusted" in res["steps"][-1]["detail"]
    finally:
        srv.close()


# ---------------------------------------------------------- credentials ---- #
class _FakeBao:
    def __init__(self, data):
        self.data = data
        self.writes = []

    def read(self, name):
        if name not in self.data:
            raise KeyError(name)
        return self.data[name]

    def write(self, name, data):
        self.writes.append((name, data))
        self.data[name] = data


def test_credentials_page_first_then_bao_put_paths(monkeypatch):
    key = {"username": "mamba-ro", "cert_name": "mamba", "private_key_pem": "K"}
    bao = _FakeBao({"apic": {**key, "username": "shared"}, "apic/DC2": {**key, "username": "dc2"},
                    "sites/7": {**key, "username": "page"}, "avi": {"placeholder": "true"}})
    monkeypatch.setattr(sites, "get_secrets", lambda: bao)
    assert sites.credentials(sites.SiteCfg("apic", "DC2", "u", id=7))["username"] == "page"
    assert sites.credentials(sites.SiteCfg("apic", "DC2", "u", id=8))["username"] == "dc2"
    assert sites.credentials(sites.SiteCfg("apic", "DC9", "u", id=9))["username"] == "shared"
    st = sites.credential_status(sites.SiteCfg("apic", "DC9", "u", id=9))
    assert st == {"set": True, "path": "secret/mamba/apic", "username": "shared", "from": "shared"}
    with pytest.raises(KeyError):
        sites.credentials(sites.SiteCfg("avi", "main", "u", id=3))  # placeholder only
    assert sites.credential_status(sites.SiteCfg("avi", "main", "u", id=3))["set"] is False
    with pytest.raises(ValueError):
        sites.write_credentials(sites.SiteCfg("avi", "main", "u", id=3), {"username": "x"})
    sites.write_credentials(sites.SiteCfg("avi", "main", "u", id=3), {"username": " ro ", "password": "p"})
    assert bao.writes == [("sites/3", {"username": "ro", "password": "p"})]
    assert sites.credential_status(sites.SiteCfg("avi", "main", "u", id=3))["from"] == "page"


# ---------------------------------------------------------------- Avi ---- #
def test_several_avi_sites_are_read_and_tagged():
    from app.connectors.avi_lb import AviClient
    from app.engine.critical_triage import collect_avi

    async def go():
        sites.set_snapshot([sites.SiteCfg("avi", "North", "https://n"), sites.SiteCfg("avi", "South", "https://s")])
        fleet = AviClient.from_settings()
        vs = await fleet.virtual_services()
        assert {v.site for v in vs} == {"North", "South"}
        assert set((await fleet.versions()).keys()) == {"North", "South"}
        obs = await collect_avi(fleet)
        assert obs and all(o.title.startswith(("North: ", "South: ")) for o in obs)
        await fleet.aclose()
        sites.set_snapshot([sites.SiteCfg("avi", "North", "https://n")])
        one = AviClient.from_settings()
        assert {v.site for v in await one.virtual_services()} == {""}  # single site: output unchanged
        await one.aclose()

    asyncio.run(go())


def test_vault_unreadable_is_not_reported_as_missing_login(monkeypatch):
    """A sealed vault after a host restart must not read as "no credentials" (people re-entered logins)."""
    import pytest

    from app import sites

    class Sealed:
        def read(self, path):
            raise RuntimeError("Vault is sealed")

    class InvalidPath(Exception):
        pass

    class Empty:
        def read(self, path):
            raise InvalidPath(path)

    site = sites.SiteCfg(id=7, kind="apic", name="DC9", url="https://apic9")
    monkeypatch.setattr(sites, "get_secrets", lambda: Sealed())
    with pytest.raises(KeyError, match="could not read OpenBao.*sealed.*docker compose up -d"):
        sites.credentials(site)
    monkeypatch.setattr(sites, "get_secrets", lambda: Empty())
    with pytest.raises(KeyError, match="no apic credentials"):
        sites.credentials(site)
