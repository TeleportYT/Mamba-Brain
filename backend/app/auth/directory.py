"""Directory finder: look up AD groups and people by part of a name, for the Access page.

The search runs over the same verified-TLS connection sign-in uses, bound as one of:
* the read-only account in OpenBao secret/mamba/ldap (username, password), when one is stored
* otherwise the admin who is searching, with the password they type for it. It is used for that one bind
  and is never stored, cached, logged or put in a URL.

One request is one bind: a wrong password is never retried, so searching can't lock an account by itself.
"""

from __future__ import annotations

import asyncio
import logging
import re

from app.auth.ad_ldap import _INVISIBLE, AuthError, _escape, connect, guid_of
from app.config import get_secrets, get_settings

log = logging.getLogger("mamba.directory")

LIMIT = 25  # shown, per kind
FETCH = 200  # asked from AD, per kind: AD returns matches in no useful order, so the best are picked here
MIN_CHARS = 2
_ACCOUNT_DISABLED = 0x2
# Domain Users / Guests / Computers / Domain Controllers: AD keeps their members as each account's "primary
# group" and never lists them, so a rule on one of these would match nobody.
_PRIMARY_GROUP_RIDS = {"513", "514", "515", "516"}

_FIELDS = {
    "group": ("cn", "sAMAccountName", "displayName", "description"),
    "user": ("cn", "sAMAccountName", "displayName", "mail", "userPrincipalName"),
}
_CLASS = {
    "group": "(objectClass=group)",
    "user": "(objectCategory=person)(objectClass=user)",
}


def clean_query(q: str) -> str:
    """The typed text without invisible direction marks or odd spacing. Quotes stay: Hebrew acronyms use them."""
    import unicodedata

    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", q.translate(_INVISIBLE))).strip()


def build_filter(kind: str, q: str) -> str:
    """Every word must appear in some name field, in any order ("levi alice" finds "Alice Levi"). Words are
    matched one by one, so an invisible mark next to a space inside the AD name does not hide it either."""
    if re.match(r"(?i)^(cn|ou)\s*=.+,\s*dc\s*=", q):  # a pasted DN
        dn = re.sub(r"\s*,\s*(?=(?:cn|ou|dc)\s*=)", ",", q, flags=re.I)
        return f"(&{_CLASS[kind]}(distinguishedName={_escape(dn)}))"
    if kind == "user" and "\\" in q:  # CORP\dana
        q = q.split("\\")[-1]
    words = "".join("(|" + "".join(f"({f}=*{_escape(w)}*)" for f in _FIELDS[kind]) + ")" for w in q.split())
    return f"(&{_CLASS[kind]}{words})"


def place_of(dn: str) -> str:
    """Where it sits in AD, top first: 'CN=x,OU=Teams,OU=IT,DC=corp' -> 'IT / Teams'."""
    from ldap3.utils.dn import parse_dn

    try:
        parts = [value for attr, value, _ in parse_dn(dn)[1:] if attr.lower() in ("ou", "cn")]
    except Exception:  # an unusual DN: show it as it is
        return dn
    return " / ".join(re.sub(r"\\(.)", r"\1", p) for p in reversed(parts))


def _rank(row: dict, q: str) -> tuple:
    """Exact names first, then names that start with the text, then the rest by name."""
    names = [clean_query(row["name"]).casefold(), row["account"].casefold()]
    q = q.casefold()
    return (q not in names, not any(n.startswith(q) for n in names), row.get("disabled", False), names[0])


def _row(kind: str, e) -> dict:
    def val(attr: str) -> str:
        v = e[attr].value if attr in e else None
        return str(v[0] if isinstance(v, list) and v else v or "")

    row = {"kind": kind, "name": val("displayName") or val("cn") if kind == "user" else val("cn"),
           "account": val("sAMAccountName"), "dn": str(e.entry_dn), "place": place_of(str(e.entry_dn)),
           "object_id": guid_of(e), "description": val("description")}
    if kind == "user":
        row |= {"mail": val("mail"), "disabled": bool(int(val("userAccountControl") or 0) & _ACCOUNT_DISABLED)}
    else:
        sid = val("objectSid")
        row["unusable"] = sid.startswith("S-1-5-21-") and sid.rsplit("-", 1)[-1] in _PRIMARY_GROUP_RIDS
    return row


def _search_sync(q: str, kinds: list[str], username: str, password: str) -> dict:
    from ldap3 import SUBTREE

    base = get_settings().ldap_base_dn
    conn = connect(username, password, receive_timeout=20)
    results: list[dict] = []
    more = False
    try:
        for kind in kinds:
            extra = ["userAccountControl"] if kind == "user" else ["objectSid"]
            attrs = sorted({*_FIELDS[kind], "description", "objectGUID", *extra})
            conn.search(base, build_filter(kind, q), SUBTREE, attributes=attrs, size_limit=FETCH, time_limit=15)
            code = conn.result["result"]
            if code not in (0, 3, 4):  # 3 time limit, 4 size limit: what was found so far is still useful
                log.warning("directory search failed: %s %s", conn.result.get("description"),
                            str(conn.result.get("message"))[:200])
                raise AuthError(f"the directory refused the search ({conn.result.get('description')})")
            rows = sorted((_row(kind, e) for e in conn.entries), key=lambda r: _rank(r, q))
            more = more or code != 0 or len(rows) > LIMIT
            results += rows[:LIMIT]
    except AuthError:
        raise
    except Exception as exc:
        log.warning("directory search failed: %s: %s", type(exc).__name__, str(exc)[:200])
        raise AuthError("the directory did not answer the search in time") from exc
    finally:
        conn.unbind()
    return {"results": results, "more": more}


_DEMO = [
    ("group", "Network Team", "Network-Team", "HQ / IT / Teams", "Network engineers"),
    ("group", "צוות ממבה", "mamba-team", "HQ / IT / Net / Teams", ""),
    ("group", "NOC (HQ)", "noc-hq", "HQ / IT", "Night operations"),
    ("group", "Helpdesk", "Helpdesk", "HQ / IT / Teams", "First line support"),
    ("user", "Alice Levi", "alice", "HQ / IT / Net", "alice.levi@corp.local"),
    ("user", "דנה כהן", "dana", "HQ / IT / Net / Teams", "dana.cohen@corp.local"),
    ("user", "Ron Network", "ron.n", "HQ / IT / Net", "ron.n@corp.local"),
]


def _demo_search(q: str, kinds: list[str]) -> dict:
    """Sample directory for demo mode, matched like the real one."""
    out = []
    for kind, name, account, place, extra in _DEMO:
        hay = f"{name} {account} {extra}".casefold()
        if kind in kinds and all(w in hay for w in q.casefold().split()):
            ous = ",".join(f"OU={p}" for p in reversed(place.split(" / ")))
            row = {"kind": kind, "name": name, "account": account, "dn": f"CN={name},{ous},DC=corp,DC=local",
                   "place": place, "object_id": "", "description": extra if kind == "group" else ""}
            out.append(row | ({"mail": extra, "disabled": False} if kind == "user" else {"unusable": False}))
    return {"results": sorted(out, key=lambda r: (r["kind"], _rank(r, q))), "more": False}


async def _service_login() -> tuple[str, str]:
    """The optional read-only lookup account. Demo installs hold a placeholder there, which has no username."""
    try:
        d = await get_secrets().aread("ldap")
    except Exception as exc:  # nothing stored, or the vault is down: the admin's own password still works
        log.debug("no directory lookup account: %s", type(exc).__name__)
        return "", ""
    return str(d.get("username") or ""), str(d.get("password") or "")


async def mode() -> str:
    """How the finder signs in: demo | off (no AD configured) | account (OpenBao) | password (the admin types it)."""
    s = get_settings()
    if s.effective_auth_mode == "demo":
        return "demo"
    if not s.ldap_url:
        return "off"
    return "account" if all(await _service_login()) else "password"


async def search(q: str, kind: str, admin: str, password: str = "") -> dict:
    """kind: all | group | user. Raises AuthError with a reason an admin can act on."""
    q = clean_query(q)
    kinds = ["group", "user"] if kind == "all" else [kind]
    if get_settings().effective_auth_mode == "demo":
        return _demo_search(q, kinds)
    username = admin
    if not password:
        username, password = await _service_login()
    return await asyncio.to_thread(_search_sync, q, kinds, username, password)
