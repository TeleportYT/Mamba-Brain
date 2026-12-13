"""Access control: who can sign in, at which level, through which AD group; PC tokens; access audit.

Everyone signed in sees the levels, the group rules and their own access. Admins also see users, PC
tokens and the access audit log, add or remove extra group rules, and revoke tokens. The .env groups
(install config) are shown but can only be changed in .env, so a UI mistake can't lock admins out.
"""

from __future__ import annotations

from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth.ad_ldap import LEVELS, RANK, Principal, current_user, env_rules, require_admin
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
    rules = [{"id": None, "group": g, "role": r, "source": "config", "note": "", "created_by": "", "created_at": None}
             for g, r in env_rules()]
    rules += [{"id": r.id, "group": r.group, "role": r.role, "source": "page", "note": r.note,
               "created_by": r.created_by, "created_at": _iso(r.created_at)}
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
    return {k: inner[k] for k in ("role", "groups", "reason", "group") if k in inner}


class RuleIn(BaseModel):
    group: str = Field(min_length=1, max_length=400)
    role: str
    note: str = Field(default="", max_length=200)


@router.post("/rules")
async def add_rule(body: RuleIn, user: Principal = Depends(require_admin),
                   session: AsyncSession = Depends(get_session)):
    group = body.group.strip()
    if body.role not in RANK:
        raise HTTPException(400, f"level must be one of {', '.join(RANK)}")
    if any(c in group for c in "()*\x00"):
        raise HTTPException(400, "a group is a name or a DN; ( ) * are not allowed")
    if any(g.lower() == group.lower() for g, _ in env_rules()):
        raise HTTPException(409, "this group is already set in the install config (.env)")
    if (await session.exec(select(AccessRule).where(AccessRule.group == group))).first():
        raise HTTPException(409, "a rule for this group already exists")
    rule = AccessRule(group=group, role=body.role, note=body.note.strip(), created_by=user.username)
    session.add(rule)
    await session.commit()
    await audit(session, user.username, "access.rule.added", target=group, detail={"role": body.role, "group": group})
    return {"id": rule.id}


@router.delete("/rules/{rule_id}")
async def remove_rule(rule_id: int, user: Principal = Depends(require_admin),
                      session: AsyncSession = Depends(get_session)):
    rule = await session.get(AccessRule, rule_id)
    if not rule:
        raise HTTPException(404, "no such rule")
    await session.delete(rule)
    await session.commit()
    await audit(session, user.username, "access.rule.removed", target=rule.group,
                detail={"role": rule.role, "group": rule.group})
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
