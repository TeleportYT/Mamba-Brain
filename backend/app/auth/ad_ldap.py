"""Active Directory login (LDAPS bind as the user) + JWT sessions.

* The user's own credentials are used for the bind; Mamba never stores them.
* Group mapping uses LDAP_MATCHING_RULE_IN_CHAIN so nested AD groups work.
* Three access levels, each granted by one or more AD groups or to a single user (highest level wins):
    viewer   -> MAMBA_LDAP_VIEWER_GROUP   (empty by default: no viewer level)
    engineer -> MAMBA_LDAP_ENGINEER_GROUP (default Mamba-Engineers)
    admin    -> MAMBA_LDAP_ADMIN_GROUP    (default Mamba-Admins)
  Each setting takes several groups separated by ';', as a CN ("NOC-Leads") or a full DN.
  Admins can add more group -> level and user -> level rules on the Access page (table accessrule); the
  .env groups stay as the bootstrap and cannot be removed from the UI. Anyone no rule covers is refused.
* A rule picked in the directory finder carries the object's GUID and matches on that alone, so it survives
  a rename or a move, and a new account that reuses an old user name does not inherit its access.
* The level is read at login and carried in the session; a change applies at the next login.
"""

from __future__ import annotations

import asyncio
import logging
import re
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


ROLES = ("viewer", "engineer", "admin")  # lowest to highest
RANK = {r: i for i, r in enumerate(ROLES)}

# What each level can do. Shown on the Access page and enforced by require_engineer / require_admin.
LEVELS: list[dict] = [
    {"role": "viewer", "label": "Viewer", "summary": "Sees everything and can ask The Watcher.",
     "can": ["See alerts, suggestions, knowledge, jobs and the Brain page",
             "Ask The Watcher, attach files to a question and run read-only checks",
             "Read the team's saved investigations",
             "Connect a PC (personal read-only MCP token)"]},
    {"role": "engineer", "label": "Engineer", "summary": "Works the environment with The Watcher.",
     "can": ["Everything a viewer can",
             "Create and assign tasks, act on suggestions",
             "Save, continue, hand over and close investigations",
             "Teach The Watcher, give answer feedback, propose memory",
             "Record incident resolutions and post-mortems, submit change reviews"]},
    {"role": "admin", "label": "Admin", "summary": "Owns what The Watcher knows and runs.",
     "can": ["Everything an engineer can",
             "Approve or reject memory and knowledge",
             "Manage jobs, schedules, integrations and the digest",
             "Manage access: group and user permissions, PC tokens, audit log"]},
]


# Invisible direction marks that Hebrew/Arabic text copied from Windows often carries, and quotes around values.
_INVISIBLE = dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"))


def clean_group(value: str) -> str:
    """A group name as typed in .env or on the Access page, without invisible marks, quotes or odd spacing."""
    import unicodedata

    v = unicodedata.normalize("NFC", value.translate(_INVISIBLE)).strip().strip('"\'').strip()
    return re.sub(r"\s+", " ", v)


def group_key(value: str) -> str:
    """What a configured group is compared on: the CN for a plain name, the whole DN (spacing around ',' and
    '=' ignored) for a DN. Case-insensitive."""
    v = clean_group(value)
    if "=" in v:
        v = re.sub(r"\s*([,=])\s*", r"\1", v)
    return v.casefold()


def groups_of(value: str) -> list[str]:
    """'A; B' -> ['A', 'B']. ';' separates groups because a DN contains commas."""
    return [clean_group(g) for g in (value or "").split(";") if clean_group(g)]


def env_rules() -> list[tuple[str, str]]:
    """(group, role) pairs from the install config (.env)."""
    s = get_settings()
    out: list[tuple[str, str]] = []
    for role, value in (("admin", s.ldap_admin_group), ("engineer", s.ldap_engineer_group),
                        ("viewer", s.ldap_viewer_group)):
        out += [(g, role) for g in groups_of(value)]
    return out


@dataclass(frozen=True)
class Rule:
    """One "who -> level" rule, as sign-in evaluates it."""

    name: str  # group: CN or DN; user: sign-in name
    role: str
    kind: str = "group"  # group | user
    object_id: str = ""  # objectGUID, when known
    label: str = ""

    @property
    def shown(self) -> str:
        """How the person's own access page names what gave them the level."""
        return f"Personal permission ({self.name})" if self.kind == "user" else self.label or self.name


def user_key(value: str) -> str:
    """'CORP\\Dana', 'dana@corp.local' and 'dana' are the same sign-in name."""
    return clean_group(value).split("\\")[-1].split("@")[0].strip().lower()


def covering(rules: list[Rule], *, sam: str, user_id: str, group_keys: set[str], group_ids: set[str]) -> list[Rule]:
    """The rules that apply to this person. A rule with an object id matches on the id alone."""
    def covers(r: Rule) -> bool:
        if r.kind == "user":
            return r.object_id == user_id if r.object_id else user_key(r.name) == sam.lower()
        return r.object_id in group_ids if r.object_id else group_key(r.name) in group_keys

    return [r for r in rules if r.role in RANK and covers(r)]


def highest(rules: list[Rule]) -> str | None:
    return max((r.role for r in rules), key=RANK.__getitem__, default=None)


@dataclass
class Principal:
    username: str
    display_name: str
    role: str  # viewer | engineer | admin
    scope: str = "ui"  # ui | mcp
    groups: tuple[str, ...] = ()
    jti: str = ""

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def at_least_engineer(self) -> bool:
        return RANK.get(self.role, 0) >= RANK["engineer"]

    def public(self) -> dict:
        return {"username": self.username, "display_name": self.display_name, "role": self.role,
                "scope": self.scope, "groups": list(self.groups)}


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


def _tls_hint(exc: Exception) -> str:
    """Why an LDAPS/StartTLS connection failed, in words an admin can act on (no hostnames)."""
    text = f"{type(exc).__name__} {exc}".lower()
    if "hostname" in text or "doesn't match" in text or "ip address mismatch" in text:
        return "the DC certificate does not carry the name in MAMBA_LDAP_URL: use the DC's own FQDN"
    if "certificate verify failed" in text or "unable to get local issuer" in text or "self signed" in text \
            or "self-signed" in text:
        return "the DC certificate is not trusted: add the domain's root CA to tls/ca.pem"
    if "expired" in text:
        return "the DC certificate has expired"
    if "timed out" in text or "timeout" in text:
        return "no answer from the DC on that port: check MAMBA_LDAP_URL and the firewall"
    if "refused" in text:
        return "connection refused: the DC does not listen on that port (try ldaps://...:636 or ldap://...:389)"
    if "name or service not known" in text or "nodename nor servname" in text or "getaddrinfo" in text:
        return "the DC name in MAMBA_LDAP_URL does not resolve"
    return "see the backend log"


def bind_name(username: str) -> str:
    """The name for an LDAP simple bind. AD accepts a UPN (user@corp.local) or DOMAIN\\user."""
    s = get_settings()
    if "@" in username:
        return username
    sam = username.split("\\")[-1]
    if s.ldap_upn_suffix:
        return f"{sam}@{s.ldap_upn_suffix}"
    return f"{s.ldap_user_domain}\\{sam}"


def connect(username: str, password: str, *, receive_timeout: int | None = None):
    """A directory connection bound as this account, always inside verified TLS. The caller unbinds it."""
    import ssl

    from ldap3 import SIMPLE, Connection, Server, Tls

    s = get_settings()
    if not password:
        raise AuthError("empty password")  # prevents anonymous/unauthenticated bind
    if not s.ldap_url:
        raise AuthError("Active Directory is not configured on this server (MAMBA_LDAP_URL is empty in .env)")
    ca = s.tls_verify()
    tls = Tls(validate=ssl.CERT_REQUIRED, version=ssl.PROTOCOL_TLS_CLIENT,
              ca_certs_file=ca if isinstance(ca, str) else None)
    ldaps = s.ldap_url.lower().startswith("ldaps://")
    server = Server(s.ldap_url, use_ssl=ldaps, tls=tls, connect_timeout=5)
    # Simple bind, always inside TLS (LDAPS, or StartTLS on ldap://). NTLM is not used: it needs MD4,
    # which current OpenSSL builds (including this image's) no longer provide.
    conn = Connection(server, user=bind_name(username), password=password, authentication=SIMPLE,
                      read_only=True, raise_exceptions=False, receive_timeout=receive_timeout)
    try:
        conn.open()
        if not ldaps and not conn.start_tls():
            raise AuthError("the directory refused StartTLS; use ldaps:// (passwords are never sent in clear)")
    except AuthError:
        raise
    except Exception as exc:
        log.warning("LDAP connection failed: %s: %s", type(exc).__name__, str(exc)[:300])
        raise AuthError(f"cannot reach the directory over TLS ({_tls_hint(exc)})") from exc
    if not conn.bind():
        raise AuthError("invalid credentials")
    return conn


def guid_of(entry) -> str:
    """objectGUID as text ('' if the directory did not return it)."""
    import uuid

    raw = entry.objectGUID.raw_values if "objectGUID" in entry else []
    return str(uuid.UUID(bytes_le=raw[0])) if raw and len(raw[0]) == 16 else ""


def _ldap_authenticate_sync(username: str, password: str, extra_rules: list[Rule] | None = None) -> Principal:
    from ldap3 import SUBTREE

    s = get_settings()
    sam = username.split("\\")[-1].split("@")[0]
    conn = connect(username, password)
    try:
        conn.search(s.ldap_base_dn, f"(&(objectClass=user)(sAMAccountName={_escape(sam)}))", SUBTREE,
                    attributes=["distinguishedName", "displayName", "objectGUID"])
        if not conn.entries:
            raise AuthError("user not found")
        entry = conn.entries[0]
        user_dn, user_guid = str(entry.distinguishedName), guid_of(entry)
        display = str(entry.displayName.value or sam) if "displayName" in entry else sam
        rules = [Rule(clean_group(g), r) for g, r in env_rules()] + list(extra_rules or [])
        # Every group the user is in, nested included (LDAP_MATCHING_RULE_IN_CHAIN), in one query. They are
        # matched here rather than in the LDAP filter, so a configured name may differ from AD in case, DN
        # spacing or invisible direction marks (common with Hebrew names) and still match.
        conn.search(s.ldap_base_dn,
                    f"(&(objectClass=group)(member:1.2.840.113556.1.4.1941:={_escape(user_dn)}))",
                    SUBTREE, attributes=["cn", "sAMAccountName", "objectGUID"])
        found = [(str(e.cn.value or ""), str(e.entry_dn), str(e.sAMAccountName.value or "")) for e in conn.entries]
        found_ids = {guid_of(e) for e in conn.entries} - {""}
    finally:
        conn.unbind()
    # a group is known by its CN (the name in AD Users and Computers), its pre-Windows-2000 name or its DN
    found_keys = {group_key(v) for row in found for v in row if v}

    granted = covering(rules, sam=sam, user_id=user_guid, group_keys=found_keys, group_ids=found_ids)
    role = highest(granted)
    if role is None:
        # Stays in the on-prem log: what AD returned, to compare with MAMBA_LDAP_*_GROUP.
        log.warning("login refused for %s: in %d groups under %s, none configured. AD groups: %s; configured: %s",
                    sam, len(found), s.ldap_base_dn, [cn for cn, _, _ in found][:50],
                    [r.name for r in rules if r.kind == "group"])
        raise AuthError("not a member of a Mamba AD group")
    return Principal(username=sam.lower(), display_name=display, role=role,
                     groups=tuple(dict.fromkeys(r.shown for r in granted)))


async def db_rules() -> list[Rule]:
    """The group and user rules admins added on the Access page."""
    from sqlmodel import select

    from app.db import session_scope
    from app.models import AccessRule

    async with session_scope() as session:
        rows = (await session.exec(select(AccessRule))).all()
    return [Rule(r.group, r.role, r.kind, r.object_id, r.label) for r in rows]


async def authenticate(username: str, password: str) -> Principal:
    s = get_settings()
    if s.effective_auth_mode == "demo":
        # Demo login: password "mamba"; "admin*" -> admin, "view*" -> viewer, anyone else -> engineer.
        if password != "mamba":
            raise AuthError("demo mode: password is 'mamba'")
        u = username.lower().strip() or "engineer"
        role = "admin" if u.startswith("admin") else "viewer" if u.startswith("view") else "engineer"
        group = next((g for g, r in env_rules() if r == role), f"demo-{role}s")
        return Principal(u, u.title(), role, groups=(group,))
    return await asyncio.to_thread(_ldap_authenticate_sync, username, password, await db_rules())


def issue_token(p: Principal, *, scope: str = "ui", ttl: timedelta | None = None, jti: str = "") -> str:
    s = get_settings()
    now = datetime.now(UTC)
    exp = now + (ttl or timedelta(minutes=s.jwt_ttl_minutes))
    claims = {"sub": p.username, "name": p.display_name, "role": p.role, "scope": scope,
              "groups": list(p.groups), "iat": int(now.timestamp()), "exp": int(exp.timestamp()),
              "iss": "mamba-brain"}
    if jti:
        claims["jti"] = jti
    return jwt.encode(claims, _jwt_secret(), algorithm=ALGO)


def decode_token(token: str) -> Principal:
    try:
        c = jwt.decode(token, _jwt_secret(), algorithms=[ALGO], issuer="mamba-brain")
    except jwt.PyJWTError as exc:
        raise AuthError(str(exc)) from exc
    role = c.get("role", "viewer")
    return Principal(c["sub"], c.get("name", c["sub"]), role if role in RANK else "viewer", c.get("scope", "ui"),
                     tuple(c.get("groups") or ()), c.get("jti", ""))


_last_used: dict[str, float] = {}


async def check_token(p: Principal) -> None:
    """PC (MCP) tokens are recorded at issue: refuse one that was revoked or never recorded."""
    if p.scope != "mcp":
        return
    import time

    from sqlmodel import select

    from app.db import session_scope
    from app.models import AccessToken, utcnow

    if not p.jti:
        raise AuthError("token predates revocation support; issue a new one on the Connect PC page")
    async with session_scope() as session:
        t = (await session.exec(select(AccessToken).where(AccessToken.jti == p.jti))).first()
        if t is None or t.revoked_at is not None:
            raise AuthError("token revoked")
        if time.monotonic() - _last_used.get(p.jti, 0) > 300:  # at most one write per token per 5 min
            _last_used[p.jti] = time.monotonic()
            t.last_used_at = utcnow()
            session.add(t)
            await session.commit()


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
        p = decode_token(token)
        await check_token(p)
        return p
    except AuthError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc


async def require_engineer(user: Principal = Depends(current_user)) -> Principal:
    if not user.at_least_engineer:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "viewer access is read-only: engineer level needed")
    return user


async def require_admin(user: Principal = Depends(current_user)) -> Principal:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin level needed")
    return user
