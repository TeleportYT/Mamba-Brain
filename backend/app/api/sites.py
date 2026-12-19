"""Sites page: the APIC clusters and Avi controllers Mamba reads.

Everyone signed in can see the list (names, URLs, TLS mode, last test). Admins add, edit, disable, delete and
test sites, choose TLS per site, and set each site's login. Logins go straight to OpenBao
(secret/mamba/sites/<id>) and are never returned: the page only learns whether one is set and its username.
Every change is in the audit log. Mamba stays read-only towards the sites whatever is set here.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app import sites
from app.auth.ad_ldap import Principal, current_user, require_admin
from app.db import get_session
from app.events import audit
from app.models import Site

router = APIRouter(prefix="/api/sites", tags=["sites"])

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
OPTION_KEYS = {"avi": ("tenant", "api_version"), "apic": ()}


class SiteIn(BaseModel):
    kind: str
    name: str
    url: str
    enabled: bool = True
    tls_mode: str = "ca"
    tls_cert_pem: str = ""
    options: dict[str, str] = Field(default_factory=dict)
    note: str = ""


class SitePatch(BaseModel):
    name: str | None = None
    url: str | None = None
    enabled: bool | None = None
    tls_mode: str | None = None
    tls_cert_pem: str | None = None
    options: dict[str, str] | None = None
    note: str | None = None


class CredentialsIn(BaseModel):
    username: str = ""
    password: str = ""  # avi
    cert_name: str = ""  # apic: the X.509 certificate name on the APIC user
    private_key_pem: str = ""  # apic


class CertIn(BaseModel):
    url: str


def _iso(d):
    return d.isoformat() if d else None


def _clean_url(url: str) -> str:
    url = url.strip().rstrip("/")
    try:
        sites._host_port(url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return url


def _check_pem(pem: str) -> dict:
    try:
        return sites.cert_info(pem)
    except Exception:
        raise HTTPException(422, "the pinned certificate is not a valid PEM certificate") from None


def _validate(kind: str, name: str, tls_mode: str, pem: str, options: dict[str, str]) -> dict[str, str]:
    if kind not in sites.KINDS:
        raise HTTPException(422, f"kind must be one of {', '.join(sites.KINDS)}")
    if not NAME_RE.match(name):
        raise HTTPException(422, "name: 1-40 letters, digits, '-', '_' or '.', starting with a letter or digit")
    if tls_mode not in sites.TLS_MODES:
        raise HTTPException(422, f"tls_mode must be one of {', '.join(sites.TLS_MODES)}")
    if tls_mode == "pin":
        if not pem.strip():
            raise HTTPException(422, "pin needs the server certificate: use 'Fetch certificate' first")
        _check_pem(pem)
    return {k: str(v).strip() for k, v in (options or {}).items() if k in OPTION_KEYS[kind] and str(v).strip()}


def _view(r: Site, admin: bool) -> dict:
    cfg = sites._cfg(r)
    out = {"id": r.id, "kind": r.kind, "name": r.name, "url": r.url, "enabled": r.enabled, "tls_mode": r.tls_mode,
           "options": r.options or {}, "note": r.note, "source": r.source, "created_by": r.created_by,
           "created_at": _iso(r.created_at), "updated_by": r.updated_by, "updated_at": _iso(r.updated_at),
           "last_test": r.last_test or None, "cert": None, "credentials": None}
    if r.tls_cert_pem:
        try:
            out["cert"] = sites.cert_info(r.tls_cert_pem)
        except Exception:
            out["cert"] = {"error": "saved certificate unreadable"}
    if admin:
        out["credentials"] = sites.credential_status(cfg) if not _demo() else {
            "set": True, "path": "", "username": "demo", "from": "demo"}
    return out


def _demo() -> bool:
    from app.config import get_settings

    return get_settings().demo_mode


async def _get(session: AsyncSession, sid: int) -> Site:
    r = await session.get(Site, sid)
    if r is None:
        raise HTTPException(404, "no such site")
    return r


async def _taken(session: AsyncSession, kind: str, name: str, not_id: int | None = None) -> bool:
    rows = (await session.exec(select(Site).where(Site.kind == kind))).all()
    return any(x.name.lower() == name.lower() and x.id != not_id for x in rows)


@router.get("")
async def list_sites(user: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    await sites.refresh(session)
    rows = (await session.exec(select(Site).order_by(Site.kind, Site.name))).all()  # type: ignore[arg-type]
    from app.config import get_settings

    if user.is_admin:  # logins come from the cache; a cold read waits in a thread, not on the event loop
        await sites.warm_secrets()
    return {"sites": [_view(r, user.is_admin) for r in rows], "can_edit": user.is_admin,
            "kinds": list(sites.KINDS), "tls_modes": list(sites.TLS_MODES),
            "env_seeded": any(r.source == "env" for r in rows), "demo": get_settings().demo_mode}


@router.post("")
async def create_site(body: SiteIn, admin: Principal = Depends(require_admin),
                      session: AsyncSession = Depends(get_session)):
    name, url = body.name.strip(), _clean_url(body.url)
    opts = _validate(body.kind, name, body.tls_mode, body.tls_cert_pem, body.options)
    if await _taken(session, body.kind, name):
        raise HTTPException(409, f"there is already a {body.kind} site named {name}")
    r = Site(kind=body.kind, name=name, url=url, enabled=body.enabled, tls_mode=body.tls_mode,
             tls_cert_pem=body.tls_cert_pem.strip() + "\n" if body.tls_mode == "pin" else "", options=opts,
             note=body.note.strip()[:300], source="page", created_by=admin.username, updated_by=admin.username)
    session.add(r)
    await session.commit()
    await session.refresh(r)
    await audit(session, admin.username, "site.added", f"{r.kind}:{r.name}", url=r.url, tls_mode=r.tls_mode)
    await sites.refresh(session)
    return _view(r, True)


@router.patch("/{sid}")
async def update_site(sid: int, body: SitePatch, admin: Principal = Depends(require_admin),
                      session: AsyncSession = Depends(get_session)):
    r = await _get(session, sid)
    changed: dict = {}
    name = body.name.strip() if body.name is not None else r.name
    url = _clean_url(body.url) if body.url is not None else r.url
    mode = body.tls_mode if body.tls_mode is not None else r.tls_mode
    pem = body.tls_cert_pem if body.tls_cert_pem is not None else r.tls_cert_pem
    opts = _validate(r.kind, name, mode, pem if mode == "pin" else "",
                     body.options if body.options is not None else (r.options or {}))
    if name != r.name:
        if await _taken(session, r.kind, name, r.id):
            raise HTTPException(409, f"there is already a {r.kind} site named {name}")
        changed["name"] = [r.name, name]
        r.name = name
    if url != r.url:
        changed["url"] = [r.url, url]
        r.url = url
    if mode != r.tls_mode:
        changed["tls_mode"] = [r.tls_mode, mode]
        r.tls_mode = mode
    new_pem = pem.strip() + "\n" if mode == "pin" and pem.strip() else ""
    if new_pem != (r.tls_cert_pem or ""):
        changed["certificate"] = (_check_pem(new_pem)["sha256"] if new_pem else "removed")
        r.tls_cert_pem = new_pem
    if opts != (r.options or {}):
        changed["options"] = opts
        r.options = opts
    if body.enabled is not None and body.enabled != r.enabled:
        changed["enabled"] = body.enabled
        r.enabled = body.enabled
    if body.note is not None and body.note.strip()[:300] != r.note:
        r.note = body.note.strip()[:300]
        changed["note"] = True
    if changed:
        r.updated_by, r.updated_at = admin.username, datetime.now(UTC)
        if {"url", "tls_mode", "certificate"} & changed.keys():
            r.last_test = {}  # an old result would describe a different connection
        session.add(r)
        await session.commit()
        await session.refresh(r)
        await audit(session, admin.username, "site.changed", f"{r.kind}:{r.name}", **changed)
        await sites.refresh(session)
    return _view(r, True)


@router.delete("/{sid}")
async def delete_site(sid: int, admin: Principal = Depends(require_admin),
                      session: AsyncSession = Depends(get_session)):
    r = await _get(session, sid)
    label = f"{r.kind}:{r.name}"
    await session.delete(r)
    await session.commit()
    cleared = False
    if not _demo():
        try:  # overwrite the page's own login for this site (older bao-put.sh paths are left alone)
            await asyncio.to_thread(sites.clear_credentials, sid)
            cleared = True
        except Exception:
            pass
    await audit(session, admin.username, "site.removed", label, login_cleared=cleared)
    await sites.refresh(session)
    return {"ok": True}


@router.put("/{sid}/credentials")
async def set_credentials(sid: int, body: CredentialsIn, admin: Principal = Depends(require_admin),
                          session: AsyncSession = Depends(get_session)):
    r = await _get(session, sid)
    if _demo():
        raise HTTPException(409, "demo mode has no OpenBao logins to set")
    try:
        await asyncio.to_thread(sites.write_credentials, sites._cfg(r), body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except Exception as exc:
        raise HTTPException(502, f"OpenBao refused the write: {type(exc).__name__}") from None
    r.last_test = {}
    session.add(r)
    await session.commit()
    await audit(session, admin.username, "site.login.set", f"{r.kind}:{r.name}", username=body.username.strip())
    return await asyncio.to_thread(sites.credential_status, sites._cfg(r))


@router.post("/certificate")
async def fetch_certificate(body: CertIn, admin: Principal = Depends(require_admin)):
    """Read the certificate a server presents now, so an admin can compare its fingerprint and pin it."""
    url = _clean_url(body.url)
    if _demo():
        raise HTTPException(409, "demo mode: the demo sites have no real server to read a certificate from")
    try:
        pem = await sites.fetch_certificate(url)
    except Exception as exc:
        raise HTTPException(502, f"could not read the certificate: {sites._explain(exc)}") from None
    return {"pem": pem, "info": sites.cert_info(pem)}


@router.post("/{sid}/test")
async def test_site(sid: int, admin: Principal = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    r = await _get(session, sid)
    await sites.refresh(session)
    res = await sites.test_site(sites._cfg(r))
    r.last_test = {k: res[k] for k in ("ok", "status", "steps", "at")}
    session.add(r)
    await session.commit()
    await audit(session, admin.username, "site.tested", f"{r.kind}:{r.name}", status=res["status"])
    return res
