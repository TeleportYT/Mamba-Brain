"""Site registry: the APIC clusters and Avi controllers Mamba reads.

Admins manage sites on the Sites page (stored in the `site` table). On the first start of a release that has
this table, the sites in .env (MAMBA_APIC_SITES or MAMBA_APIC_URL, MAMBA_AVI_SITES or MAMBA_AVI_URL) are copied
in once; after that the page is the source of truth and .env site settings are ignored.

Connectors are synchronous to set up, so every process keeps an in-memory snapshot of the table, refreshed
every few seconds (`start_refresher`) and at once after a change made through the API. Before the first
refresh (unit tests, a CLI that did not call `refresh`) the snapshot falls back to .env.

Per site TLS:
  ca   verify the server against the internal CA bundle (tls/ca.pem) and check the hostname
  pin  trust exactly one server certificate, saved on the page (for self-signed APIC/Avi certificates);
       no hostname check, since default certificates rarely carry the DNS name
  off  no verification at all (lab only; credentials could be read by anyone in the path)

Credentials are never stored in the database. Set on the page, they are written to OpenBao at
secret/mamba/sites/<id> and can never be read back through the API. Older installs keep working with the
paths loaded by bao-put.sh: apic/<NAME>, then apic, and avi.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import socket
import ssl
import time
from dataclasses import dataclass, field
from datetime import UTC
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

from app.config import get_secrets, get_settings

log = logging.getLogger("mamba.sites")

KINDS = ("apic", "avi")
TLS_MODES = ("ca", "pin", "off")
CRED_KEYS = {"apic": ("username", "cert_name", "private_key_pem"), "avi": ("username", "password")}
SEEDED = "sites.seeded"
REFRESH_S = 10.0


@dataclass(frozen=True)
class SiteCfg:
    kind: str
    name: str
    url: str
    tls_mode: str = "ca"
    tls_cert_pem: str = ""
    options: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)
    id: int | None = None
    enabled: bool = True


_snapshot: list[SiteCfg] | None = None
_loaded_at = 0.0


# ---------------------------------------------------------------- .env ---- #
def _pairs(raw: str) -> list[tuple[str, str]]:
    out = []
    for part in (raw or "").split(","):
        if "=" in part:
            name, url = (x.strip() for x in part.split("=", 1))
            if name and url:
                out.append((name, url))
    return out


def env_sites() -> list[SiteCfg]:
    """What .env describes (the bootstrap, and the fallback before the table is loaded)."""
    s = get_settings()
    if s.demo_mode:
        from app.connectors import fixtures

        return ([SiteCfg("apic", n, u) for n, u in fixtures.APIC_DEMO_SITES]
                + [SiteCfg("avi", s.avi_site_name or "main", "https://avi.demo")])
    apic_tls = "ca" if s.apic_verify_tls else "off"
    avi_tls = "ca" if s.avi_verify_tls else "off"
    apic = _pairs(s.apic_sites) or ([(s.apic_site_name or "main", s.apic_url)] if s.apic_url else [])
    avi = _pairs(s.avi_sites) or ([(s.avi_site_name or "main", s.avi_url)] if s.avi_url else [])
    return ([SiteCfg("apic", n, u, apic_tls) for n, u in apic]
            + [SiteCfg("avi", n, u, avi_tls) for n, u in avi])


# ------------------------------------------------------------ snapshot ---- #
def all_sites(kind: str | None = None) -> list[SiteCfg]:
    rows = _snapshot if _snapshot is not None else env_sites()
    return [x for x in rows if kind is None or x.kind == kind]


def current(kind: str) -> list[SiteCfg]:
    """Enabled sites of one kind, in page order."""
    return [x for x in all_sites(kind) if x.enabled]


def get(kind: str, name: str) -> SiteCfg | None:
    for x in all_sites(kind):
        if x.name.lower() == name.lower():
            return x
    return None


def set_snapshot(rows: list[SiteCfg] | None) -> None:
    """Tests and refresh(): replace what every connector sees."""
    global _snapshot, _loaded_at
    _snapshot = rows
    _loaded_at = time.monotonic()


def _cfg(row) -> SiteCfg:
    return SiteCfg(kind=row.kind, name=row.name, url=row.url, tls_mode=row.tls_mode or "ca",
                   tls_cert_pem=row.tls_cert_pem or "", options=dict(row.options or {}), id=row.id,
                   enabled=bool(row.enabled))


async def refresh(session=None) -> list[SiteCfg] | None:
    """Load the table into the snapshot. Before the one-time seed has run, keep the .env fallback."""
    from sqlmodel import select

    from app.db import session_scope
    from app.models import AuditLog, Site

    async def load(sess):
        rows = (await sess.exec(select(Site).order_by(Site.kind, Site.id))).all()  # type: ignore[arg-type]
        if rows:
            return [_cfg(r) for r in rows]
        seeded = (await sess.exec(select(AuditLog.id).where(AuditLog.action == SEEDED).limit(1))).first()
        return [] if seeded else None

    if session is not None:
        rows = await load(session)
    else:
        async with session_scope() as sess:
            rows = await load(sess)
    set_snapshot(rows)
    return rows


async def seed_from_env(session=None) -> int:
    """Copy the .env sites into the table once (first start of this release). Returns rows added."""
    from sqlmodel import select

    from app.db import session_scope
    from app.models import AuditLog, Site

    async def run(sess) -> int:
        if (await sess.exec(select(Site.id).limit(1))).first() is not None:
            return 0
        if (await sess.exec(select(AuditLog.id).where(AuditLog.action == SEEDED).limit(1))).first() is not None:
            return 0
        rows = env_sites()
        for x in rows:
            sess.add(Site(kind=x.kind, name=x.name, url=x.url, tls_mode=x.tls_mode, source="env",
                          created_by="install", updated_by="install"))
        sess.add(AuditLog(actor="system", action=SEEDED, target="sites",
                          detail={"apic": [x.name for x in rows if x.kind == "apic"],
                                  "avi": [x.name for x in rows if x.kind == "avi"]}))
        await sess.commit()
        log.info("sites: copied %d site(s) from .env into the Sites page", len(rows))
        return len(rows)

    try:
        if session is not None:
            return await run(session)
        async with session_scope() as sess:
            return await run(sess)
    except Exception as exc:  # two processes seeding at once: the unique constraint stops the second
        log.info("sites: seed skipped (%s)", exc)
        return 0


async def _refresher(interval: float) -> None:
    while True:
        try:
            await refresh()
        except Exception as exc:  # the database being down must not stop anything else
            log.info("sites refresh failed: %s", exc)
        try:  # keep every login in the cache, so connectors built on the event loop never wait for OpenBao
            await warm_secrets()
        except Exception as exc:
            log.info("OpenBao warm-up failed: %s", exc)
        try:  # approved skills imported from Claude Code (Sources page), in this process too
            from app import claude_import

            await claude_import.refresh_skills()
        except Exception as exc:
            log.info("imported skills refresh failed: %s", exc)
        try:  # the names the team confirmed on the network map, for search and answers in this process
            from app.engine import topology

            await topology.refresh_terms()
        except Exception as exc:
            log.info("network map refresh failed: %s", exc)
        await asyncio.sleep(interval)


async def warm_secrets() -> None:
    s = get_settings()
    if s.demo_mode or not get_secrets().available:
        return
    paths = [p for site in all_sites() for p in credential_paths(site)]
    paths += ["grafana"] * bool(s.grafana_url) + ["ndo"] * bool(s.ndo_url) + ["smb", "llm"]
    await get_secrets().warm(paths)


def start_refresher(interval: float = REFRESH_S) -> asyncio.Task:
    return asyncio.create_task(_refresher(interval))


# ----------------------------------------------------------------- TLS ---- #
@lru_cache(maxsize=64)
def pinned_context(pem: str) -> ssl.SSLContext:
    """Trust exactly this certificate (it becomes the only trust anchor; it need not be a CA).

    The handshake still proves the server holds the matching private key, so a man in the middle without
    that key is refused before any credential is sent. No hostname check: pinning replaces it."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(cadata=pem)
    ctx.verify_flags = (ctx.verify_flags | ssl.VERIFY_X509_PARTIAL_CHAIN) & ~ssl.VERIFY_X509_STRICT
    return ctx


def verify(site: SiteCfg) -> bool | str | ssl.SSLContext:
    """httpx `verify=` value for a site."""
    if site.tls_mode == "off":
        return False
    if site.tls_mode == "pin":
        if not site.tls_cert_pem:
            raise ValueError(f"{site.kind} site {site.name}: TLS is set to 'pin' but no certificate is saved")
        return pinned_context(site.tls_cert_pem)
    return get_settings().tls_verify(True)


def cert_info(pem: str) -> dict[str, Any]:
    """Display facts about a certificate (public data only)."""
    from cryptography import x509
    from cryptography.x509.oid import NameOID

    c = x509.load_pem_x509_certificate(pem.encode())

    def cn(name) -> str:
        v = name.get_attributes_for_oid(NameOID.COMMON_NAME)
        return str(v[0].value) if v else name.rfc4514_string()

    try:
        sans = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
            x509.DNSName)
    except x509.ExtensionNotFound:
        sans = []
    der = c.public_bytes(_der())
    return {"subject": cn(c.subject), "issuer": cn(c.issuer), "self_signed": c.subject == c.issuer,
            "not_after": c.not_valid_after_utc.astimezone(UTC).isoformat(),
            "sha256": ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest()), "dns_names": list(sans)[:10]}


def _der():
    from cryptography.hazmat.primitives.serialization import Encoding

    return Encoding.DER


def _host_port(url: str) -> tuple[str, int]:
    u = urlparse(url if "://" in url else f"https://{url}")
    if u.scheme != "https" or not u.hostname:
        raise ValueError("URL must be https://host[:port]")
    return u.hostname, u.port or 443


def _fetch_sync(url: str, timeout: float) -> str:
    host, port = _host_port(url)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # only to READ the certificate for an admin to confirm; nothing is sent
    with socket.create_connection((host, port), timeout=timeout) as raw, \
            ctx.wrap_socket(raw, server_hostname=host) as tls:
        der = tls.getpeercert(binary_form=True)
    if not der:
        raise ValueError("server sent no certificate")
    return ssl.DER_cert_to_PEM_cert(der)


async def fetch_certificate(url: str, timeout: float = 8.0) -> str:
    """The certificate a server presents right now (PEM). Used to show it for pinning; no request is sent."""
    return await asyncio.to_thread(_fetch_sync, url, timeout)


# --------------------------------------------------------- credentials ---- #
def _complete(kind: str, data: dict | None) -> bool:
    return bool(data) and all(data.get(k) for k in CRED_KEYS[kind])  # type: ignore[union-attr]


def _read(path: str, errors: list[str] | None = None) -> dict:
    try:
        return get_secrets().read(path) or {}
    except Exception as exc:
        if errors is not None and type(exc).__name__ != "InvalidPath":  # InvalidPath = nothing stored there
            errors.append(f"{type(exc).__name__}: {exc}"[:160])
        return {}


def credential_paths(site: SiteCfg) -> list[str]:
    """OpenBao paths tried in order: the page's own, then the older bao-put.sh paths."""
    own = [f"sites/{site.id}"] if site.id else []
    if site.kind == "apic":
        return own + [f"apic/{site.name}", "apic"]
    return own + ["avi"]


def credentials(site: SiteCfg) -> dict:
    errors: list[str] = []
    for p in credential_paths(site):
        data = _read(p, errors)
        if _complete(site.kind, data):
            return data
    if errors and len(errors) == len(credential_paths(site)):
        # every read failed: the login may well be stored, the vault just can't be read (sealed after a host
        # restart, OpenBao down, AppRole expired). Saying "no credentials" here sent people to re-enter logins.
        raise KeyError(f"could not read OpenBao for site {site.name}: {errors[0]}. If the host restarted, run "
                       "`docker compose up -d` in the install folder (it unseals the vault).")
    raise KeyError(f"no {site.kind} credentials in OpenBao for site {site.name} "
                   f"(tried {', '.join('secret/mamba/' + p for p in credential_paths(site))})")


def credential_status(site: SiteCfg) -> dict[str, Any]:
    """Where this site's login comes from, for the page. Never returns a password or key."""
    for p in credential_paths(site):
        data = _read(p)
        if _complete(site.kind, data):
            shared = p in ("apic", "avi")
            return {"set": True, "path": f"secret/mamba/{p}", "username": str(data.get("username", "")),
                    "from": "page" if p.startswith("sites/") else "shared" if shared else "bao-put"}
    return {"set": False, "path": "", "username": "", "from": ""}


def write_credentials(site: SiteCfg, data: dict[str, str]) -> None:
    if not site.id:
        raise ValueError("save the site first")
    missing = [k for k in CRED_KEYS[site.kind] if not str(data.get(k, "")).strip()]
    if missing:
        raise ValueError("missing: " + ", ".join(missing))
    get_secrets().write(f"sites/{site.id}", {k: str(data[k]).strip() if k != "private_key_pem" else str(data[k])
                                             for k in CRED_KEYS[site.kind]})


def clear_credentials(site_id: int) -> None:
    get_secrets().write(f"sites/{site_id}", {"cleared": "true"})


# ---------------------------------------------------------------- test ---- #
def _handshake_sync(url: str, ctx: ssl.SSLContext, timeout: float) -> None:
    host, port = _host_port(url)
    with socket.create_connection((host, port), timeout=timeout) as raw, ctx.wrap_socket(raw, server_hostname=host):
        pass


def _trust_context(site: SiteCfg) -> ssl.SSLContext | None:
    from app.connectors.readonly import ssl_context

    v = verify(site)
    if v is False:
        return None
    if isinstance(v, ssl.SSLContext):
        return v
    ctx = ssl_context(v)
    return ctx if isinstance(ctx, ssl.SSLContext) else ssl.create_default_context()


def _explain(exc: Exception) -> str:
    import httpx

    msg = str(exc)
    if isinstance(exc, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in msg:
        if "Hostname mismatch" in msg or "doesn't match" in msg:
            return "certificate does not match the host name (use pin, or a URL with the name in the certificate)"
        return "certificate not trusted (add its CA to tls/ca.pem, or pin this certificate)"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return f"login refused ({code}): check the username and key/password"
        return f"HTTP {code} from {exc.request.url.path}"
    if isinstance(exc, KeyError):
        return msg.strip("'\"")
    if isinstance(exc, ValueError):
        return msg
    if isinstance(exc, (socket.gaierror,)):
        return "host name does not resolve"
    if isinstance(exc, (ConnectionRefusedError, TimeoutError, socket.timeout)) or "timed out" in msg:
        return "no connection (refused or timed out)"
    return f"{type(exc).__name__}: {msg}"[:200]


async def test_site(site: SiteCfg, timeout: float = 8.0) -> dict[str, Any]:
    """Connect, check TLS the way the site is set, log in and make one small read-only GET.

    The result holds only pass/fail, timings and counts (no fabric data), so it can be shown and stored."""
    from datetime import datetime

    steps: list[dict[str, Any]] = []
    cert: dict[str, Any] | None = None

    async def step(name: str, coro) -> Any:
        t = time.perf_counter()
        try:
            out = await coro
            steps.append({"step": name, "ok": True, "detail": out[0] if isinstance(out, tuple) else str(out or "ok"),
                          "ms": int((time.perf_counter() - t) * 1000)})
            return out
        except Exception as exc:
            steps.append({"step": name, "ok": False, "detail": _explain(exc),
                          "ms": int((time.perf_counter() - t) * 1000)})
            return None

    demo = get_settings().demo_mode
    if not demo:
        async def reach():
            nonlocal cert
            pem = await fetch_certificate(site.url, timeout)
            cert = cert_info(pem)
            return (f"TLS answered; certificate {cert['subject']} (issuer {cert['issuer']}), "
                    f"expires {cert['not_after'][:10]}")

        if await step("connect", reach()) is None:
            return _result(site, steps, cert, datetime)

        async def trust():
            if site.tls_mode == "off":
                return "verification is OFF for this site"
            if site.tls_mode == "pin" and cert and site.tls_cert_pem:
                pinned = cert_info(site.tls_cert_pem)["sha256"]
                if pinned != cert["sha256"]:
                    raise ValueError("the server's certificate changed since it was pinned "
                                     f"(now {cert['sha256'][:23]}...): check it, then fetch and pin it again")
            ctx = _trust_context(site)
            await asyncio.to_thread(_handshake_sync, site.url, ctx, timeout)  # type: ignore[arg-type]
            return ("pinned certificate matches" if site.tls_mode == "pin"
                    else "certificate trusted by tls/ca.pem and matches the host name")

        if await step("tls", trust()) is None:
            return _result(site, steps, cert, datetime)

    async def read():
        if site.kind == "apic":
            from app.connectors.aci_apic import ApicClient

            c = ApicClient.for_site(site.name, site.url)
            try:
                n = await c.count("fabricNode")
            finally:
                await c.aclose()
            return f"signed in; read-only GET ok ({n} fabric nodes)"
        from app.connectors.avi_lb import AviClient

        c = AviClient.for_site(site)
        try:
            v = await c.version()
            await c.certificates()  # a read that needs X-Avi-Version: proves the version we send is accepted
        finally:
            await c.aclose()
        how = "detected" if c._auto else "set on this page"
        return (f"signed in; read-only GET ok (controller version {v or 'unknown'}, "
                f"API version {c.api_version or '?'} {how})")

    await step("login + read", read())
    return _result(site, steps, cert, datetime)


def _result(site: SiteCfg, steps: list[dict], cert: dict | None, datetime) -> dict[str, Any]:
    ok = bool(steps) and all(s["ok"] for s in steps)
    warn = site.tls_mode == "off"
    return {"ok": ok, "status": "fail" if not ok else "warn" if warn else "pass", "steps": steps, "cert": cert,
            "at": datetime.now(UTC).isoformat()}


# ----------------------------------------------------------------- CLI ---- #
def _tsv() -> str:
    """`python -m app.sites`: kind, name, url, tls_mode, pinned SHA-256 or -, enabled (for offline/preflight.sh)."""
    async def go():
        try:
            await refresh()
        except Exception as exc:
            import sys

            print(f"sites table not readable ({exc}); listing .env", file=sys.stderr)
    asyncio.run(go())
    lines = []
    for x in all_sites():
        pin = cert_info(x.tls_cert_pem)["sha256"] if x.tls_mode == "pin" and x.tls_cert_pem else "-"  # never empty
        lines.append("\t".join((x.kind, x.name, x.url, x.tls_mode, pin, "1" if x.enabled else "0")))
    return "\n".join(lines)


if __name__ == "__main__":
    print(_tsv())
