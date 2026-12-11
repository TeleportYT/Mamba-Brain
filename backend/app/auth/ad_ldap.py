"""Active Directory login (LDAPS bind as the user) + JWT sessions.

* The user's own credentials are used for the bind; Mamba never stores them.
* Group mapping uses LDAP_MATCHING_RULE_IN_CHAIN so nested AD groups work.
* Mamba-Admins -> role "admin" (approve memory, manage watchers)
  Mamba-Engineers -> role "engineer". Anyone in neither group is refused.
"""

from __future__ import annotations

import asyncio
import logging
import secrets as pysecrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_secrets, get_settings

log = logging.getLogger("mamba.auth")
ALGO = "HS256"
_bearer = HTTPBearer(auto_error=False)
_dev_secret = pysecrets.token_urlsafe(48)


@dataclass
class Principal:
    username: str
    display_name: str
    role: str  # admin | engineer
    scope: str = "ui"  # ui | mcp

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


class AuthError(Exception):
    pass


def _jwt_secret() -> str:
    sec = get_secrets().get("platform", "jwt_secret")
    if sec:
        return sec
    if get_settings().demo_mode:
        return _dev_secret
    raise RuntimeError("jwt_secret missing from OpenBao secret/mamba/platform")


def _escape(value: str) -> str:
    from ldap3.utils.conv import escape_filter_chars

    return escape_filter_chars(value)


def bind_name(username: str) -> str:
    """The name for an LDAP simple bind. AD accepts a UPN (user@corp.local) or DOMAIN\\user."""
    s = get_settings()
    if "@" in username:
        return username
    sam = username.split("\\")[-1]
    if s.ldap_upn_suffix:
        return f"{sam}@{s.ldap_upn_suffix}"
    return f"{s.ldap_user_domain}\\{sam}"


def _ldap_authenticate_sync(username: str, password: str) -> Principal:
    import ssl

    from ldap3 import SIMPLE, SUBTREE, Connection, Server, Tls

    s = get_settings()
    if not password:
        raise AuthError("empty password")  # prevents anonymous/unauthenticated bind
    sam = username.split("\\")[-1].split("@")[0]
    ca = s.tls_verify()
    tls = Tls(validate=ssl.CERT_REQUIRED, version=ssl.PROTOCOL_TLS_CLIENT,
              ca_certs_file=ca if isinstance(ca, str) else None)
    ldaps = s.ldap_url.lower().startswith("ldaps://")
    server = Server(s.ldap_url, use_ssl=ldaps, tls=tls, connect_timeout=5)
    # Simple bind, always inside TLS (LDAPS, or StartTLS on ldap://). NTLM is not used: it needs MD4,
    # which current OpenSSL builds (including this image's) no longer provide.
    conn = Connection(server, user=bind_name(username), password=password, authentication=SIMPLE,
                      read_only=True, raise_exceptions=False)
    try:
        conn.open()
        if not ldaps and not conn.start_tls():
            raise AuthError("the directory refused StartTLS; use ldaps:// (passwords are never sent in clear)")
    except AuthError:
        raise
    except Exception as exc:
        log.warning("LDAP connection failed: %s", type(exc).__name__)
        raise AuthError("cannot reach the directory over TLS") from exc
    if not conn.bind():
        raise AuthError("invalid credentials")
    try:
        conn.search(s.ldap_base_dn, f"(&(objectClass=user)(sAMAccountName={_escape(sam)}))", SUBTREE,
                    attributes=["distinguishedName", "displayName"])
        if not conn.entries:
            raise AuthError("user not found")
        entry = conn.entries[0]
        user_dn = str(entry.distinguishedName)
        display = str(entry.displayName) if "displayName" in entry else sam
        groups: set[str] = set()
        for g in (s.ldap_admin_group, s.ldap_engineer_group):
            conn.search(s.ldap_base_dn,
                        f"(&(objectClass=group)(cn={_escape(g)})"
                        f"(member:1.2.840.113556.1.4.1941:={_escape(user_dn)}))",
                        SUBTREE, attributes=["cn"])
            if conn.entries:
                groups.add(g)
    finally:
        conn.unbind()
    if s.ldap_admin_group in groups:
        role = "admin"
    elif s.ldap_engineer_group in groups:
        role = "engineer"
    else:
        raise AuthError("not a member of a Mamba AD group")
    return Principal(username=sam.lower(), display_name=display, role=role)


async def authenticate(username: str, password: str) -> Principal:
    s = get_settings()
    if s.effective_auth_mode == "demo":
        # Demo login: password "mamba"; usernames starting with "admin" get the admin role.
        if password != "mamba":
            raise AuthError("demo mode: password is 'mamba'")
        u = username.lower().strip() or "engineer"
        return Principal(u, u.title(), "admin" if u.startswith("admin") else "engineer")
    return await asyncio.to_thread(_ldap_authenticate_sync, username, password)


def issue_token(p: Principal, *, scope: str = "ui", ttl: timedelta | None = None) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    exp = now + (ttl or timedelta(minutes=s.jwt_ttl_minutes))
    claims = {"sub": p.username, "name": p.display_name, "role": p.role, "scope": scope,
              "iat": int(now.timestamp()), "exp": int(exp.timestamp()), "iss": "mamba-brain"}
    return jwt.encode(claims, _jwt_secret(), algorithm=ALGO)


def decode_token(token: str) -> Principal:
    try:
        c = jwt.decode(token, _jwt_secret(), algorithms=[ALGO], issuer="mamba-brain")
    except jwt.PyJWTError as exc:
        raise AuthError(str(exc)) from exc
    return Principal(c["sub"], c.get("name", c["sub"]), c.get("role", "engineer"), c.get("scope", "ui"))


async def current_user(
    request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> Principal:
    token = creds.credentials if creds else request.cookies.get("mamba_session")
    if not token:
        # EventSource cannot set headers; allow ?token= for the SSE stream only.
        if request.url.path.endswith("/stream"):
            token = request.query_params.get("token")
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not authenticated")
    try:
        return decode_token(token)
    except AuthError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc


async def require_admin(user: Principal = Depends(current_user)) -> Principal:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Mamba-Admins only")
    return user
