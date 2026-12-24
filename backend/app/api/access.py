"""Access control: who can sign in, at which level, by group or in person; PC tokens; audit.

Everyone signed in sees the levels, the rules and their own access. Admins also see users, PC
tokens and the access audit log, find groups and people in AD, add or remove rules, and revoke tokens. The .env groups
(install config) are shown but can only be changed in .env, so a UI mistake can't lock admins out.
"""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth import directory
from app.auth.ad_ldap import (
    LEVELS,
    RANK,
    AuthError,
    Principal,
    clean_group,
    current_user,
    env_rules,
    group_key,
    require_admin,
    user_key,
)
from app.config import get_settings
from app.db import get_session
from app.events import audit
from app.models import AccessRule, AccessToken, AuditLog, User, utcnow

router = APIRouter(prefix="/api/access", tags=["access"])

ACCESS_ACTIONS = ("login", "login.failed", "mcp_token.issued", "access.rule.added", "access.rule.removed",
                  "access.token.revoked")


def _iso(d):
    return d.isoformat() if d else None


@router.get("")
async def overview(user: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    s = get_settings()
    rules = [{"id": None, "kind": "group", "group": g, "label": "", "role": r, "source": "config",
              "note": "", "created_by": "", "created_at": None}
             for g, r in env_rules()]
    rules += [{"id": r.id, "kind": r.kind, "group": r.group, "label": r.label, "role": r.role, "source": "page",
               "note": r.note, "created_by": r.created_by, "created_at": _iso(r.created_at)}
              for r in (await session.exec(select(AccessRule).order_by(AccessRule.id))).all()]  # type: ignore
    demo = s.effective_auth_mode == "demo"
    out: dict = {
        "me": user.public(),
        "levels": LEVELS,
        "rules": sorted(rules, key=lambda r: (-RANK.get(r["role"], 0), r["source"] != "config", r["group"].lower())),
        "directory": {"mode": "demo" if demo else "ad", "host": "" if demo else (urlparse(s.ldap_url).hostname or ""),
                      "base_dn": "" if demo else s.ldap_base_dn, "session_hours": round(s.jwt_ttl_minutes / 60, 1)},
        "my_tokens": [_token(t) for t in (await session.exec(
            select(AccessToken).where(AccessToken.username == user.username)
            .order_by(AccessToken.issued_at.desc()).limit(20))).all()],  # type: ignore
    }
    if user.is_admin:
        out["directory"]["finder"] = await directory.mode()
        users = (await session.exec(select(User).order_by(User.last_login.desc()).limit(500))).all()  # type: ignore
        out["users"] = [{"username": u.username, "display_name": u.display_name, "role": u.role,
                         "groups": u.groups or [], "last_login": _iso(u.last_login), "logins": u.login_count or 0}
                        for u in users]
        out["tokens"] = [_token(t) for t in (await session.exec(
            select(AccessToken).order_by(AccessToken.issued_at.desc()).limit(200))).all()]  # type: ignore
        events = (await session.exec(select(AuditLog).where(AuditLog.action.in_(ACCESS_ACTIONS))  # type: ignore
                                     .order_by(AuditLog.id.desc()).limit(60))).all()  # type: ignore
        out["events"] = [{"at": _iso(e.at), "actor": e.actor, "action": e.action, "target": e.target,
                          "detail": _safe_detail(e.detail)} for e in events]
    return out


def _token(t: AccessToken) -> dict:
    now = utcnow()
    exp = t.expires_at.replace(tzinfo=now.tzinfo) if t.expires_at.tzinfo is None else t.expires_at
    state = "revoked" if t.revoked_at else "expired" if exp < now else "active"
    return {"id": t.id, "ref": t.jti[:8], "username": t.username, "role": t.role, "issued_at": _iso(t.issued_at),
            "expires_at": _iso(t.expires_at), "last_used_at": _iso(t.last_used_at), "revoked_at": _iso(t.revoked_at),
            "revoked_by": t.revoked_by, "state": state}


def _safe_detail(d: dict | None) -> dict:
    """Only the fields the page shows (never anything credential-like)."""
    d = d or {}
    inner = d.get("detail") if isinstance(d.get("detail"), dict) else d
    return {k: inner[k] for k in ("role", "groups", "reason", "group", "kind", "label") if k in inner}


class FindIn(BaseModel):
    q: str = Field(max_length=400)
    kind: Literal["all", "group", "user"] = "all"
    password: str = Field(default="", max_length=256, repr=False)  # the admin's own, for this one lookup


@router.post("/directory/search")
async def find_in_directory(body: FindIn, user: Principal = Depends(require_admin)):
    """Groups and people in AD by part of a name. POST, so neither the text nor a password lands in a URL."""
    if len(directory.clean_query(body.q)) < directory.MIN_CHARS:
        raise HTTPException(400, f"type at least {directory.MIN_CHARS} characters")
    how = await directory.mode()
    if how == "password" and not body.password:
        raise HTTPException(400, "enter your AD password to search the directory")
    try:
        return await directory.search(body.q, body.kind, user.username, body.password)
    except AuthError as exc:
        # never 401: the page would take it for an expired session and sign the admin out
        reason = str(exc)
        if reason == "invalid credentials":
            reason = ("AD rejected your password" if body.password else
                      "AD rejected the lookup account stored in secret/mamba/ldap")
        raise HTTPException(502, reason) from exc


class RuleIn(BaseModel):
    group: str = Field(min_length=1, max_length=400)  # a group's name or DN, or a user's sign-in name
    role: str
    kind: Literal["group", "user"] = "group"
    label: str = Field(default="", max_length=200)
    object_id: str = Field(default="", pattern=r"^([0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12})?$")
    note: str = Field(default="", max_length=200)


@router.post("/rules")
async def add_rule(body: RuleIn, user: Principal = Depends(require_admin),
                   session: AsyncSession = Depends(get_session)):
    is_user = body.kind == "user"
    name = user_key(body.group) if is_user else clean_group(body.group)
    label = clean_group(body.label)
    if body.role not in RANK:
        raise HTTPException(400, f"level must be one of {', '.join(RANK)}")
    if not name or any(c in name for c in "*\x00") or (is_user and any(c in name for c in ',=()"/[]:;|+<>?')):
        raise HTTPException(400, "a user is a sign-in name, like dana or CORP\\dana" if is_user else
                            "a group is a name or a full DN, without *")
    if not is_user and {group_key(name), group_key(label)} & {group_key(g) for g, _ in env_rules()}:
        raise HTTPException(409, "this group is already set in the install config (.env)")
    for r in (await session.exec(select(AccessRule).where(AccessRule.kind == body.kind))).all():
        same_name = r.group == name if is_user else group_key(r.group) == group_key(name)
        if same_name or (body.object_id and r.object_id == body.object_id):
            raise HTTPException(409, f"a rule for this {body.kind} already exists")
    rule = AccessRule(kind=body.kind, group=name, label=label, object_id=body.object_id, role=body.role,
                      note=body.note.strip(), created_by=user.username)
    session.add(rule)
    await session.commit()
    await audit(session, user.username, "access.rule.added", target=name, detail=_audited(rule))
    return {"id": rule.id}


def _audited(r: AccessRule) -> dict:
    return {"role": r.role, "group": r.group, "kind": r.kind, "label": r.label}


@router.delete("/rules/{rule_id}")
async def remove_rule(rule_id: int, user: Principal = Depends(require_admin),
                      session: AsyncSession = Depends(get_session)):
    rule = await session.get(AccessRule, rule_id)
    if not rule:
        raise HTTPException(404, "no such rule")
    await session.delete(rule)
    await session.commit()
    await audit(session, user.username, "access.rule.removed", target=rule.group, detail=_audited(rule))
    return {"ok": True}


@router.post("/tokens/{token_id}/revoke")
async def revoke_token(token_id: int, user: Principal = Depends(current_user),
                       session: AsyncSession = Depends(get_session)):
    """Admins revoke any PC token; everyone can revoke their own."""
    t = await session.get(AccessToken, token_id)
    if not t or (t.username != user.username and not user.is_admin):
        raise HTTPException(404, "no such token")
    if t.revoked_at is None:
        t.revoked_at, t.revoked_by = utcnow(), user.username
        session.add(t)
        await session.commit()
        await audit(session, user.username, "access.token.revoked", target=t.username, detail={"role": t.role})
    return {"ok": True}
