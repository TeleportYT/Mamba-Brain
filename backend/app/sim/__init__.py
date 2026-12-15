"""Infrastructure simulator: APIC, Avi and Grafana over real HTTP(S).

Built because development happens off-site with no access to the real
controllers. It reuses the documented-schema fixtures but adds what the
in-process mocks cannot exercise:

  * the real auth paths: APIC X.509 request-signature verification, Avi HTTP
    Basic + mandatory X-Avi-Version, Grafana bearer service-account token;
  * TLS with a private CA (the same trust path as on-prem);
  * Avi pagination with absolute `next` URLs;
  * a write tripwire: any non-GET is refused and counted. GET /sim/stats
    must always show writes == 0.

Run:  python -m app.sim serve      (ports 8443 apic DC1, 8444 avi, 8445 grafana, 8446 apic DC2,
                                    8447 integration templates, 8448 confluence)
      python -m app.sim seed       (generate creds, load them into OpenBao)
"""

from __future__ import annotations

import base64
import json
import logging
import os
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from app.connectors import fixtures

log = logging.getLogger("mamba.sim")
STATS: Counter = Counter()
AVI_PAGE_MAX = 2  # small on purpose so pagination is always exercised


def _to_httpx(request: Request, body: bytes) -> httpx.Request:
    return httpx.Request(request.method, str(request.url), headers=request.headers.raw, content=body)


def _to_starlette(resp: httpx.Response) -> Response:
    return Response(resp.content, status_code=resp.status_code, media_type="application/json")


async def _tripwire(system: str, request: Request) -> Response | None:
    STATS[f"{system}.requests"] += 1
    if request.method != "GET":
        STATS[f"{system}.writes"] += 1
        log.error("WRITE ATTEMPT on %s: %s %s", system, request.method, request.url.path)
        return JSONResponse({"error": f"simulator: {request.method} refused (Mamba must be read-only)"}, 405)
    return None


# ------------------------------------------------------------------ APIC --- #
def _parse_cookie(header: str) -> dict[str, str]:
    out = {}
    for part in header.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            out[k] = v
    return out


def make_apic(users: dict[str, bytes], system: str = "apic", handler=None) -> Starlette:
    """users: cert DN -> PEM public key (from aaaUserCert). `handler` picks the site's fixture data."""
    handler = handler or fixtures.apic_handler
    keys = {dn: serialization.load_pem_public_key(pem) for dn, pem in users.items()}

    async def handle(request: Request) -> Response:
        body = await request.body()
        if (r := await _tripwire(system, request)) is not None:
            return r
        c = _parse_cookie(request.headers.get("cookie", ""))
        dn, sig = c.get("APIC-Certificate-DN"), c.get("APIC-Request-Signature")
        if c.get("APIC-Certificate-Algorithm") != "v1.0" or dn not in keys or not sig:
            STATS[f"{system}.auth_fail"] += 1
            return _apic_err(403, "Token was invalid (Error: Token timeout)")
        raw_path = request.scope.get("raw_path") or request.url.path.encode()
        qs = request.scope.get("query_string", b"")
        # Like a real APIC: the signature covers the URL-decoded path and query.
        target = unquote((raw_path + (b"?" + qs if qs else b"")).decode("latin-1")).encode()
        payload = request.method.encode() + target + body
        try:
            keys[dn].verify(base64.b64decode(sig), payload, padding.PKCS1v15(), hashes.SHA256())  # type: ignore[union-attr]
        except (InvalidSignature, ValueError):
            STATS[f"{system}.auth_fail"] += 1
            return _apic_err(403, "Signature verification failed")
        return _to_starlette(handler(_to_httpx(request, body)))

    return Starlette(routes=[Route("/sim/stats", stats), Route("/{p:path}", handle, methods=_ALL)])


def _apic_err(code: int, text: str) -> JSONResponse:
    return JSONResponse({"totalCount": "1", "imdata": [{"error": {"attributes": {"code": str(code), "text": text}}}]},
                        code)


# ------------------------------------------------------------------- Avi --- #
def make_avi(username: str, password: str, *, system: str = "avi", version: str = "22.1.6",
             tag: str = "") -> Starlette:
    """An Avi controller on `version`. Like a real one, it refuses X-Avi-Version newer than itself and needs
    the header everywhere except /api/initial-data (fixtures.avi_handler_for)."""
    expected = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
    controller = fixtures.avi_handler_for(version, tag)

    async def handle(request: Request) -> Response:
        body = await request.body()
        if (r := await _tripwire(system, request)) is not None:
            return r
        if request.headers.get("authorization") != expected:
            STATS[f"{system}.auth_fail"] += 1
            return JSONResponse({"error": "Authentication credentials were not provided."}, 401)
        resp = controller(_to_httpx(request, body))
        data = resp.json()
        if resp.status_code == 200 and isinstance(data, dict) and "results" in data:
            page = int(request.query_params.get("page", "1"))
            size = min(int(request.query_params.get("page_size", "25")), AVI_PAGE_MAX)
            items = data["results"]
            chunk = items[(page - 1) * size: page * size]
            out: dict[str, Any] = {"count": len(items), "results": chunk}
            if page * size < len(items):
                q = dict(request.query_params)
                q.update(page=str(page + 1), page_size=str(size))
                out["next"] = str(request.url.replace(query=httpx.QueryParams(q).__str__()))
            return JSONResponse(out)
        return _to_starlette(resp)

    return Starlette(routes=[Route("/sim/stats", stats), Route("/{p:path}", handle, methods=_ALL)])


# --------------------------------------------------------------- Grafana --- #
def make_grafana(token: str) -> Starlette:
    async def handle(request: Request) -> Response:
        body = await request.body()
        if (r := await _tripwire("grafana", request)) is not None:
            return r
        if request.headers.get("authorization") != f"Bearer {token}":
            STATS["grafana.auth_fail"] += 1
            return JSONResponse({"message": "invalid API key"}, 401)
        return _to_starlette(fixtures.grafana_handler(_to_httpx(request, body)))

    return Starlette(routes=[Route("/sim/stats", stats), Route("/{p:path}", handle, methods=_ALL)])


# ---------------------------------------------- integration templates --- #
def make_integrations() -> Starlette:
    """The shipped integration templates (NetBox, F5, PAN-OS, FortiGate, Infoblox, ISE, Prometheus,
    ServiceNow, Kubernetes) with synthetic data, at /<name>/<real API path>."""
    from app.sim import integrations as sim_x

    async def handle(request: Request) -> Response:
        body = await request.body()
        if (r := await _tripwire("integrations", request)) is not None:
            return r
        return _to_starlette(sim_x.handler(_to_httpx(request, body)))

    return Starlette(routes=[Route("/sim/stats", stats), Route("/{p:path}", handle, methods=_ALL)])


def make_confluence() -> Starlette:
    """Confluence Server REST (spaces, pages, bodies) on :8448, token sim-confluence-pat."""
    from app.sim.confluence import SimConfluence

    sim = SimConfluence()

    async def handle(request: Request) -> Response:
        body = await request.body()
        resp = sim.handle(_to_httpx(request, body))
        return _to_starlette(resp)

    return Starlette(routes=[Route("/sim/stats", stats), Route("/{p:path}", handle, methods=_ALL)])


_ALL = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


async def stats(_: Request) -> JSONResponse:
    return JSONResponse(dict(STATS))


# ------------------------------------------------------------ creds/seed --- #
APIC_USER, APIC_CERT, AVI_USER = "mamba-ro", "mamba", "mamba-ro"


def generate_creds(data_dir: Path) -> dict[str, Any]:
    """Create (once) the simulated read-only service accounts."""
    import secrets

    from cryptography.hazmat.primitives.asymmetric import rsa

    data_dir.mkdir(parents=True, exist_ok=True)
    f = data_dir / "creds.json"
    if f.exists():
        return json.loads(f.read_text())
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    creds = {
        "apic": {"username": APIC_USER, "cert_name": APIC_CERT,
                 "private_key_pem": key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                      serialization.NoEncryption()).decode(),
                 "public_key_pem": key.public_key().public_bytes(
                     serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()},
        "avi": {"username": AVI_USER, "password": secrets.token_urlsafe(18)},
        "grafana": {"token": "glsa_" + secrets.token_urlsafe(24)},
    }
    f.write_text(json.dumps(creds))
    f.chmod(0o600)
    return creds


def apps_from_creds(creds: dict[str, Any]) -> tuple[Starlette, Starlette, Starlette]:
    dn = f"uni/userext/user-{creds['apic']['username']}/usercert-{creds['apic']['cert_name']}"
    # SIM_APIC_SCALE=large: every site becomes a production-sized fabric (10k EPGs, 3k BDs, 5k faults,
    # 20k endpoints, 400 leaves), filtered and paged on the server side like a real APIC
    big = os.environ.get("SIM_APIC_SCALE", "").lower() == "large"
    return (make_apic({dn: creds["apic"]["public_key_pem"].encode()}, "apic",
                      fixtures.apic_large_handler_for("DC1") if big else fixtures.apic_handler),
            make_avi(creds["avi"]["username"], creds["avi"]["password"]),
            make_grafana(creds["grafana"]["token"]))


def second_avi_from_creds(creds: dict[str, Any]) -> Starlette:
    """A second Avi controller on a newer release (31.1.1, objects prefixed dc2-), same read-only login."""
    return make_avi(creds["avi"]["username"], creds["avi"]["password"], system="avi-dc2", version="31.1.1",
                    tag="dc2")


def second_apic_from_creds(creds: dict[str, Any]) -> Starlette:
    """A second ACI site (its own APIC cluster, DC2 data). Same read-only cert, like a shared service account."""
    dn = f"uni/userext/user-{creds['apic']['username']}/usercert-{creds['apic']['cert_name']}"
    big = os.environ.get("SIM_APIC_SCALE", "").lower() == "large"
    return make_apic({dn: creds["apic"]["public_key_pem"].encode()}, "apic-dc2",
                     fixtures.apic_large_handler_for("DC2") if big else fixtures.apic_dc2_handler)
