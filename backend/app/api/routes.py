from __future__ import annotations

import json
import logging
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app import metrics
from app.auth.ad_ldap import (
    AuthError,
    Principal,
    authenticate,
    current_user,
    issue_token,
    require_admin,
    require_engineer,
)
from app.config import get_settings
from app.connectors.grafana import parse_webhook, verify_webhook
from app.db import get_session, session_scope
from app.engine import critical_triage as triage
from app.engine.reasoning import Reasoner, _language, close_clients
from app.events import audit, get_bus
from app.jobs import JOBS
from app.models import (
    Alert,
    AlertSource,
    AlertState,
    Attachment,
    AuditLog,
    AuditRun,
    ChatTurn,
    Document,
    MemoryProposal,
    ProposalStatus,
    Suggestion,
    SuggestionStatus,
    Task,
    User,
    WatcherJob,
    utcnow,
)

router = APIRouter(prefix="/api")
log = logging.getLogger("mamba.api")


# ------------------------------------------------------------------ auth --- #
class LoginIn(BaseModel):
    username: str
    password: str


@router.post("/auth/login")
async def login(body: LoginIn, response: Response, session: AsyncSession = Depends(get_session)):
    try:
        p = await authenticate(body.username, body.password)
    except AuthError as exc:
        await audit(session, body.username, "login.failed", detail={"reason": str(exc)})
        # Tell people which step failed (internal tool; the reasons name no group or account).
        reason = str(exc)
        msg = {"not a member of a Mamba AD group": "Signed in to AD, but neither you nor any of your groups has "
               "access (MAMBA_LDAP_*_GROUP or the Access page). An admin can add you on the Access page, or check "
               "the backend log for the groups AD returned.",
               "user not found": "AD accepted the password but the user is not under MAMBA_LDAP_BASE_DN.",
               "invalid credentials": "AD rejected the username or password.",
               "empty password": "Enter your password."}.get(reason, f"Sign-in failed: {reason}.")
        raise HTTPException(401, msg) from exc
    u = (await session.exec(select(User).where(User.username == p.username))).first() or User(username=p.username)
    u.display_name, u.role, u.last_login = p.display_name, p.role, utcnow()
    u.groups, u.login_count = list(p.groups), (u.login_count or 0) + 1
    session.add(u)
    await audit(session, p.username, "login", detail={"role": p.role, "groups": list(p.groups)})
    token = issue_token(p)
    response.set_cookie("mamba_session", token, httponly=True, samesite="strict",
                        secure=not get_settings().demo_mode, max_age=get_settings().jwt_ttl_minutes * 60)
    return {"token": token, "user": p.public()}


@router.post("/auth/logout")
async def logout(response: Response):
    response.delete_cookie("mamba_session")
    return {"ok": True}


@router.get("/auth/me")
async def me(user: Principal = Depends(current_user)):
    return user.public()


@router.post("/auth/mcp-token")
async def mcp_token(user: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    """Personal token for the teammate's Claude Code / Desktop MCP config."""
    from app.models import AccessToken

    jti = uuid.uuid4().hex
    tok = issue_token(user, scope="mcp", ttl=timedelta(days=90), jti=jti)
    session.add(AccessToken(jti=jti, username=user.username, role=user.role,
                            expires_at=utcnow() + timedelta(days=90)))
    await audit(session, user.username, "mcp_token.issued", target=jti[:8])
    return {"token": tok, "expires_in_days": 90}


# --------------------------------------------------------------- health --- #
@router.get("/health")
async def health():
    s = get_settings()
    return {"ok": True, "version": os.environ.get("MAMBA_APP_VERSION", "dev"), "demo_mode": s.demo_mode,
            "llm": f"{s.llm_provider}:{s.llm_model}", "embedder": s.embedder}


# --------------------------------------------------------------- alerts --- #
@router.get("/alerts")
async def alerts(state: AlertState = AlertState.verified, limit: int = 100,
                 _: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    from app.engine import history

    limit = max(1, min(limit, 500))
    rows = (await session.exec(select(Alert).where(Alert.state == state)
                               .order_by(Alert.severity, Alert.last_seen.desc()).limit(limit))).all()  # type: ignore
    counts = dict((await session.exec(select(Alert.state, func.count()).group_by(Alert.state))).all())
    by_sev = dict((await session.exec(select(Alert.severity, func.count()).where(Alert.state == state)
                                      .group_by(Alert.severity))).all())
    out, enrich, t0 = [], True, time.monotonic()
    for a in rows:  # "seen this before": the closest past incidents and their fixes, on every open alert
        d = a.model_dump()
        d["seen_before"] = []
        # Extra context only: if it fails or gets slow, the alerts still go out (handoff F12).
        if enrich and time.monotonic() - t0 < 5.0:
            try:
                d["seen_before"] = [history.as_dict(m) for m in await history.for_alert(session, a)]
            except Exception:
                log.exception("seen-before lookup failed; listing alerts without it")
                enrich = False
        out.append(d)
    # H4 + N2: which sources were read, and which alerts the team already took (acknowledged / maintenance)
    from app.engine import alert_status

    extra: dict[str, Any] = {"sources": [], "maintenance": [], "quiet": 0}
    try:
        quiet = await alert_status.quiet_info(session, list(rows))
        for d in out:
            d.update(quiet.get(d["id"], {}))
        extra = {"sources": await alert_status.sources(session),
                 "maintenance": [alert_status.window_dict(w) for w in await alert_status.windows(session, 0)],
                 "quiet": len(quiet)}
    except Exception:
        log.exception("source/acknowledgement status unavailable; listing alerts without it")
    return {"alerts": out, "counts": counts, "total": counts.get(state, 0),
            "by_severity": {str(k): v for k, v in by_sev.items()}, **extra}


class AckIn(BaseModel):
    owner: str = ""
    note: str = ""
    until: datetime | None = None  # absent = until the alert clears
    minutes: int | None = None  # alternative to `until`


@router.post("/alerts/{alert_id}/ack")
async def alert_ack(alert_id: int, body: AckIn, user: Principal = Depends(require_engineer),
                    session: AsyncSession = Depends(get_session)):
    """"Known, owned by <owner> until <time>": the alert stays listed, greyed, with who owns it (N2)."""
    from app.engine import alert_status

    a = await session.get(Alert, alert_id)
    if a is None:
        raise HTTPException(404)
    until = body.until or (datetime.now(UTC) + timedelta(minutes=body.minutes) if body.minutes else None)
    if until is not None:
        until = until if until.tzinfo else until.replace(tzinfo=UTC)
        if until <= datetime.now(UTC):
            raise HTTPException(422, "the end time is in the past")
    row = await alert_status.acknowledge(session, a, user.username, body.owner.strip(), body.note.strip(), until)
    await audit(session, user.username, "alert.ack", a.fingerprint, owner=row.owner,
                until=row.until.isoformat() if row.until else "")
    await get_bus().publish("alert.ack", {"id": alert_id, "owner": row.owner})
    return {"ok": True, "owner": row.owner, "until": row.until.isoformat() if row.until else None}


@router.delete("/alerts/{alert_id}/ack")
async def alert_unack(alert_id: int, user: Principal = Depends(require_engineer),
                      session: AsyncSession = Depends(get_session)):
    from app.engine import alert_status

    a = await session.get(Alert, alert_id)
    if a is None:
        raise HTTPException(404)
    removed = await alert_status.unacknowledge(session, a)
    if removed:
        await audit(session, user.username, "alert.unack", a.fingerprint)
        await get_bus().publish("alert.ack", {"id": alert_id, "owner": ""})
    return {"ok": removed}


class MaintenanceIn(BaseModel):
    reason: str
    source: str = ""
    site: str = ""
    match: str = ""
    starts_at: datetime | None = None  # absent = now
    ends_at: datetime | None = None
    minutes: int | None = None  # alternative to ends_at


@router.get("/maintenance")
async def maintenance_list(_: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    from app.engine import alert_status

    return {"windows": [alert_status.window_dict(w) for w in await alert_status.windows(session)]}


@router.post("/maintenance")
async def maintenance_create(body: MaintenanceIn, user: Principal = Depends(require_engineer),
                             session: AsyncSession = Depends(get_session)):
    """Planned work: alerts of this source / site / matching objects are shown greyed, not as new criticals."""
    from app.engine import alert_status
    from app.models import MaintenanceWindow

    reason = body.reason.strip()
    if not 3 <= len(reason) <= 500:
        raise HTTPException(422, "say why in 3 to 500 characters")
    if body.source and body.source not in ("aci", "avi", "grafana"):
        raise HTTPException(422, "source is aci, avi, grafana or empty")
    if not (body.source or body.site.strip() or body.match.strip()):
        raise HTTPException(422, "name a source, a site or the objects it covers")
    start = body.starts_at or datetime.now(UTC)
    start = start if start.tzinfo else start.replace(tzinfo=UTC)
    end = body.ends_at or (start + timedelta(minutes=body.minutes) if body.minutes else None)
    if end is None:
        raise HTTPException(422, "give an end time")
    end = end if end.tzinfo else end.replace(tzinfo=UTC)
    if end <= start or end - start > timedelta(days=14):
        raise HTTPException(422, "the window must end after it starts, within 14 days")
    w = MaintenanceWindow(source=body.source, site=body.site.strip()[:80], match=body.match.strip()[:200],
                          reason=reason, starts_at=start, ends_at=end, created_by=user.username)
    session.add(w)
    await session.commit()
    await session.refresh(w)
    await audit(session, user.username, "maintenance.create", str(w.id), source=w.source, site=w.site,
                match=w.match, starts_at=start.isoformat(), ends_at=end.isoformat())
    await get_bus().publish("maintenance.changed", {"id": w.id})
    return alert_status.window_dict(w)


@router.delete("/maintenance/{window_id}")
async def maintenance_cancel(window_id: int, user: Principal = Depends(require_engineer),
                             session: AsyncSession = Depends(get_session)):
    from app.models import MaintenanceWindow

    w = await session.get(MaintenanceWindow, window_id)
    if w is None or w.cancelled:
        raise HTTPException(404)
    w.cancelled = True
    session.add(w)
    await session.commit()
    await audit(session, user.username, "maintenance.cancel", str(window_id))
    await get_bus().publish("maintenance.changed", {"id": window_id})
    return {"ok": True}


@router.get("/history")
async def incident_history(q: str = "", limit: int = 50, _: Principal = Depends(current_user),
                           session: AsyncSession = Depends(get_session)):
    """Past incidents (newest first), or the ones most like `q` (a symptom, object or alert title)."""
    from app.engine import history
    from app.models import PastIncident

    if q.strip():
        matches = await history.similar(session, "", q, q, k=min(limit, 20))
        return {"incidents": [{**history.as_dict(m), "resolution": m.incident.resolution,
                               "resolved_by": m.incident.resolved_by, "source": m.incident.source} for m in matches]}
    rows = (await session.exec(select(PastIncident).order_by(PastIncident.resolved_at.desc())  # type: ignore
                               .limit(min(limit, 200)))).all()
    return {"incidents": [{**history.as_dict(history.Match(1.0, "", r, 1, [r.resolution] if r.resolution else [])),
                           "resolution": r.resolution, "resolved_by": r.resolved_by, "source": r.source}
                          for r in rows]}


class ResolutionIn(BaseModel):
    text: str


@router.post("/history/{incident_id}/resolution")
async def incident_resolution(incident_id: int, body: ResolutionIn, user: Principal = Depends(require_engineer),
                              session: AsyncSession = Depends(get_session)):
    """The team writes down what fixed it, so next time The Watcher starts from that."""
    from app.engine import history

    if not 3 <= len(body.text.strip()) <= 2000:
        raise HTTPException(422, "write the fix in 3 to 2000 characters")
    try:
        r = await history.set_resolution(session, incident_id, body.text, user.username)
    except KeyError:
        raise HTTPException(404) from None
    await audit(session, user.username, "history.resolution", str(incident_id))
    await get_bus().publish("history.resolution", {"id": incident_id})
    return r


@router.post("/history/{incident_id}/postmortem")
async def incident_postmortem(incident_id: int, user: Principal = Depends(require_engineer),
                              session: AsyncSession = Depends(get_session)):
    """Draft a blameless postmortem from the recorded facts and stage it for an admin (kind lesson, tagged
    incident:<id>). Running it again refreshes the pending draft instead of adding another."""
    from app.engine import postmortem

    try:
        p, how = await postmortem.stage(session, incident_id, user.username)
    except KeyError:
        raise HTTPException(404, "no such past incident") from None
    await audit(session, user.username, "history.postmortem", str(incident_id), proposal=p.id)
    await get_bus().publish("memory.proposed", {"id": p.id, "by": user.username})
    return {"proposal": p, "how": how}


@router.get("/history/{incident_id}/related")
async def incident_related(incident_id: int, _: Principal = Depends(current_user),
                           session: AsyncSession = Depends(get_session)):
    """Everything linked to one incident: its postmortem, runbooks for it, incidents like it, changes near it."""
    from app.engine import postmortem

    try:
        return await postmortem.related(session, incident_id)
    except KeyError:
        raise HTTPException(404, "no such past incident") from None


@router.post("/webhooks/grafana")
async def grafana_webhook(request: Request):
    body = await request.body()
    if not verify_webhook(body, dict(request.headers)):
        raise HTTPException(401, "bad signature")
    payload = json.loads(body or b"{}")
    alerts_in = parse_webhook(payload)
    firing = [a for a in alerts_in if a.state == "active"]
    resolved = [f"grafana:{a.fingerprint}" for a in alerts_in if a.state == "resolved"]
    async with session_scope() as s:
        stats = await triage.ingest(s, AlertSource.grafana, triage.grafana_observations(firing), full_snapshot=False)
        stats["resolved"] += await triage.resolve_fingerprints(s, resolved)
        await audit(s, "grafana", "webhook", detail={"alerts": len(alerts_in), **stats})
    return {"ok": True, **stats}


# ---------------------------------------------------------- suggestions --- #
@router.get("/suggestions")
async def suggestions(status: SuggestionStatus | None = None, limit: int = 200, category: str = "",
                      _: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    from sqlalchemy import case

    open_cond = (Suggestion.status == status) if status else Suggestion.status.in_(  # type: ignore[attr-defined]
        [SuggestionStatus.open, SuggestionStatus.investigating, SuggestionStatus.assigned])
    # per category over ALL open findings (U3): the panel groups "Single-member pools: 30" even past the page
    by_cat = dict((await session.exec(select(Suggestion.category, func.count()).where(open_cond)
                                      .group_by(Suggestion.category))).all())
    cond = (open_cond & (Suggestion.category == category)) if category else open_cond
    limit = max(1, min(limit, 1000))
    insight_first = case((Suggestion.category.like("insight_%"), 0), else_=1)  # type: ignore[attr-defined]
    rows = (await session.exec(select(Suggestion).where(cond).order_by(  # type: ignore
        insight_first, Suggestion.severity, Suggestion.updated_at.desc()).limit(limit))).all()  # type: ignore
    by_sev = dict((await session.exec(select(Suggestion.severity, func.count()).where(cond)
                                      .group_by(Suggestion.severity))).all())
    last = (await session.exec(select(AuditRun).order_by(AuditRun.id.desc()))).first()  # type: ignore
    return {"suggestions": rows, "total": sum(by_sev.values()), "by_severity": {str(k): v for k, v in by_sev.items()},
            "by_category": by_cat, "last_run": last.model_dump(exclude={"snapshot"}) if last else None}


class SuggestionAction(BaseModel):
    assignee: str | None = None
    note: str | None = None


@router.post("/suggestions/{sid}/{action}")
async def suggestion_action(sid: int, action: str, body: SuggestionAction | None = None,
                            user: Principal = Depends(require_engineer), session: AsyncSession = Depends(get_session)):
    sg = await session.get(Suggestion, sid)
    if not sg:
        raise HTTPException(404)
    body = body or SuggestionAction()
    out: dict[str, Any] = {}
    if action == "investigate":
        sg.status = SuggestionStatus.investigating
        out["prompt"] = (f"Investigate this audit finding and tell me if it's real, what the risk is, and a safe "
                         f"remediation plan with rollback: {sg.title}. Details: {sg.detail}")
    elif action == "dismiss":
        sg.status = SuggestionStatus.dismissed
    elif action == "assign":
        if not body.assignee:
            raise HTTPException(400, "assignee required")
        sg.status, sg.assigned_to = SuggestionStatus.assigned, body.assignee
        session.add(Task(title=sg.title, detail=sg.detail, assignee=body.assignee, created_by=user.username,
                         suggestion_id=sg.id))
    else:
        raise HTTPException(400, "action must be investigate | dismiss | assign")
    sg.updated_at = utcnow()
    session.add(sg)
    await audit(session, user.username, f"suggestion.{action}", str(sid), assignee=body.assignee, note=body.note)
    await get_bus().publish("suggestion.updated", {"id": sid, "status": sg.status})
    return {"suggestion": sg, **out}


# ---------------------------------------------------------------- brain --- #
@router.get("/brain/status")
async def brain_status(_: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    bus = get_bus()
    running = {k.split(":", 1)[1] for k, v in (await bus.get_state("job_running:*")).items() if v}
    clients = list((await bus.get_state("mcp_client:*")).values())
    docs = (await session.exec(select(func.count()).select_from(Document).where(Document.error == ""))).one()
    by_type = dict((await session.exec(select(Document.doc_type, func.count()).group_by(Document.doc_type))).all())
    jobs = (await session.exec(select(WatcherJob))).all()
    pending = (await session.exec(select(func.count()).select_from(MemoryProposal)
                                  .where(MemoryProposal.status == ProposalStatus.pending))).one()
    from app.models import DocReview

    review = (await session.exec(select(func.count()).select_from(DocReview)
                                 .where(DocReview.status == "pending"))).one()
    s = get_settings()
    from app.api.feedback import summary

    fb = await summary(session, 7)
    return {"feedback_7d": {k: fb[k] for k in ("rated", "up", "down", "satisfaction")},
            "running_jobs": sorted(running), "jobs": jobs, "mcp_clients": clients, "indexed_docs": docs,
            "docs_by_type": by_type, "pending_memory": pending, "pending_review": review,
            "version": os.environ.get("MAMBA_APP_VERSION", "dev"), "llm": f"{s.llm_provider}:{s.llm_model}",
            "embedder": s.embedder, "demo_mode": s.demo_mode}


class ChatIn(BaseModel):
    message: str
    conversation_id: str | None = None
    attachments: list[int] = []  # files added with this question (POST /api/attachments)


@router.post("/chat")
async def chat(body: ChatIn, user: Principal = Depends(current_user)):
    from app.engine import cases

    conv = body.conversation_id or uuid.uuid4().hex
    async with session_scope() as s:
        if why := await cases.refusal(s, conv, user):
            raise HTTPException(403, why)

    async def gen():
        async with session_scope() as s:
            hist = (await s.exec(select(ChatTurn).where(ChatTurn.conversation_id == conv)
                                 .order_by(ChatTurn.id))).all()  # type: ignore[arg-type]
            asked = ChatTurn(conversation_id=conv, username=user.username, role="user", content=body.message)
            s.add(asked)
            await s.flush()
            for f in (await s.exec(select(Attachment).where(
                    Attachment.id.in_(body.attachments), Attachment.conversation_id == conv,  # type: ignore[union-attr]
                    Attachment.turn_id.is_(None)))).all():  # type: ignore[union-attr]
                f.turn_id = asked.id
                s.add(f)
            case = await cases.case_of(s, conv)
            case_id = case.id if case else None
            if case:
                case.updated_at = utcnow()
                s.add(case)
            await s.commit()
            if case_id:
                await get_bus().publish("case.updated", {"id": case_id, "by": user.username, "asking": True})
            several = len({h.username for h in hist} | {user.username}) > 1
            r = Reasoner(s)
            r.asked_by, r.conversation_id = user.username, conv
            answer, citations, error, started = [], [], "", time.monotonic()
            yield {"event": "meta", "data": json.dumps({"conversation_id": conv})}
            try:
                async for ev in r.run(body.message, [
                        {"role": h.role, "content": f"{h.username}: {h.content}" if several and h.role == "user"
                         else h.content} for h in hist]):
                    if ev["type"] == "token":
                        answer.append(ev["text"])
                    elif ev["type"] == "citations":
                        citations = ev["citations"]
                    elif ev["type"] == "error":
                        error = str(ev.get("message", "error"))
                    yield {"event": ev["type"], "data": json.dumps(ev, default=str)}
            except Exception as exc:  # never drop the stream silently ("Load failed" in Safari)
                log.exception("chat failed")
                msg = f"{type(exc).__name__}: {exc}"[:300]
                error = msg
                yield {"event": "error", "data": json.dumps({"type": "error", "message": msg})}
                yield {"event": "done", "data": json.dumps({"type": "done"})}
            finally:
                await close_clients(r)
            turn = ChatTurn(conversation_id=conv, username=user.username, role="assistant", content="".join(answer),
                            citations=citations, trace=r.trace)
            s.add(turn)
            await audit(s, user.username, "chat", conv, question=body.message[:500])
            await metrics.record(s, r, source="ui", username=user.username, started=started, turn_id=turn.id,
                                 error=error, language=_language(body.message))
            from app.engine import gaps

            if await gaps.observe(s, body.message, turn.content, user.username, turn.id, error):
                await get_bus().publish("knowledge.gap", {"turn_id": turn.id})
            # after "done": the id the UI rates the answer by (POST /api/chat/turns/{id}/feedback)
            if case_id:
                await get_bus().publish("case.updated", {"id": case_id, "by": user.username})
            yield {"event": "saved", "data": json.dumps({"type": "saved", "turn_id": turn.id})}

    return EventSourceResponse(gen())


class TaskIn(BaseModel):
    title: str
    detail: str = ""
    assignee: str = "mamba"


@router.get("/tasks")
async def list_tasks(_: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    return (await session.exec(select(Task).order_by(Task.id.desc()).limit(100))).all()  # type: ignore[union-attr]


@router.post("/tasks")
async def create_task(body: TaskIn, bg: BackgroundTasks, user: Principal = Depends(require_engineer),
                      session: AsyncSession = Depends(get_session)):
    t = Task(title=body.title, detail=body.detail, assignee=body.assignee, created_by=user.username)
    session.add(t)
    await session.commit()
    await session.refresh(t)
    await audit(session, user.username, "task.create", str(t.id), assignee=body.assignee)
    await get_bus().publish("task.created", {"id": t.id})
    if body.assignee == "mamba":
        bg.add_task(_run_mamba_task, t.id)
    return t


async def _run_mamba_task(task_id: int) -> None:
    """A task assigned to Mamba is a read-only investigation; the result is the report."""
    async with session_scope() as s:
        t = await s.get(Task, task_id)
        if not t:
            return
        t.status = "running"
        s.add(t)
        await s.commit()
        r = Reasoner(s)
        out, error, started = [], "", time.monotonic()
        try:
            prompt = t.detail if t.detail.startswith(t.title) else f"{t.title}\n{t.detail}".strip()
            async for ev in r.run(prompt):
                if ev["type"] == "token":
                    out.append(ev["text"])
                elif ev["type"] == "error":
                    error = str(ev.get("message", "error"))
        finally:
            await close_clients(r)
        await metrics.record(s, r, source="task", username=t.created_by, started=started, error=error)
        t.result, t.status = "".join(out), "done"
        s.add(t)
        await s.commit()
    await get_bus().publish("task.done", {"id": task_id})


# -------------------------------------------------------------- metrics --- #
@router.get("/metrics/usage")
async def usage_metrics(days: int = 30, user: Principal = Depends(current_user),
                        session: AsyncSession = Depends(get_session)):
    """Local usage numbers (no egress). Admins also get the per-person breakdown."""
    return await metrics.usage(session, max(1, min(days, 365)), per_user=user.is_admin)


# -------------------------------------------------------- integrations --- #
@router.get("/integrations")
async def integrations_status(_: Principal = Depends(current_user)):
    """Every system The Watcher can read: built-ins and config-only REST integrations, enabled or not,
    their tools, and any integration file that failed to load (with the reason)."""
    from app import integrations

    return integrations.status()


@router.get("/skills")
async def skills_list(_: Principal = Depends(current_user)):
    """The skills The Watcher can load (name, description, files) and any skill that failed to load."""
    from app import skills

    return skills.status()


@router.post("/integrations/reload")
async def integrations_reload(admin: Principal = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    """Re-read MAMBA_INTEGRATIONS_DIR, the MCP server files and the skills folders (no restart needed)."""
    from app import integrations
    from app.integrations import mcp_servers

    integrations.reload()
    await mcp_servers.ensure_fresh()
    st = integrations.status()
    await audit(session, admin.username, "integrations.reload", "",
                loaded=[i["name"] for i in st["integrations"] if not i["builtin"]], errors=len(st["config_errors"]))
    return st


# ----------------------------------------------------------- incidents --- #
@router.get("/incidents")
async def incidents(_: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    """Open alerts grouped into incidents, with APIC changes that may have triggered them."""
    from app.engine.correlate import cached

    # One shared, cached live pass (handoff F14): polling tabs no longer each re-crawl APIC and Avi.
    incidents, _stale = await cached(session)
    return [{**i.__dict__, "correlated": i.correlated} for i in incidents]


# ------------------------------------------------------------   digest --- #
@router.get("/digest/preview")
async def digest_preview(admin: Principal = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    """The environment digest for the period since the previous digest time, without sending it."""
    from app.engine import digest

    return await digest.run(session, deliver=False)


@router.post("/digest/send")
async def digest_send(admin: Principal = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    from app.engine import digest

    try:
        r = await digest.run(session, deliver=True)
    except (RuntimeError, OSError) as exc:  # not configured, relay unreachable or refused
        raise HTTPException(502, f"digest not sent: {exc}") from exc
    await audit(session, admin.username, "digest.send", r["subject"], to=r["to"])
    return {k: r[k] for k in ("subject", "to", "summary_by", "counts", "unchecked")}


# ------------------------------------------------------------ live feed --- #
@router.get("/stream")
async def stream(_: Principal = Depends(current_user)):
    async def gen():
        yield {"event": "hello", "data": json.dumps({"at": datetime.now(UTC).isoformat()})}
        async for msg in get_bus().subscribe():
            yield {"event": "update", "data": msg}

    return EventSourceResponse(gen(), ping=15)


# ------------------------------------------------------- knowledge base --- #
@router.get("/kb/documents")
async def kb_documents(_: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    rows = (await session.exec(select(Document).order_by(Document.indexed_at.desc()))).all()  # type: ignore
    job = await session.get(WatcherJob, "smb_index")
    s = get_settings()
    return {"documents": rows, "sync": job, "share": f"\\\\{s.smb_server}\\{s.smb_share}", "paths": s.smb_path_list}


@router.get("/kb/chunks/{chunk_id}")
async def kb_chunk(chunk_id: int, around: int = 1, _: Principal = Depends(current_user),
                   session: AsyncSession = Depends(get_session)):
    """The exact passage behind an [S#] citation, with its neighbours for context and where it lives."""
    from app.models import DocChunk

    ch = await session.get(DocChunk, chunk_id)
    if ch is None:
        raise HTTPException(404, "passage not found (the document may have been re-indexed)")
    doc = await session.get(Document, ch.document_id)
    around = max(0, min(around, 3))
    near = (await session.exec(select(DocChunk).where(
        DocChunk.document_id == ch.document_id, DocChunk.ordinal >= ch.ordinal - around,
        DocChunk.ordinal <= ch.ordinal + around).order_by(DocChunk.ordinal))).all()  # type: ignore[arg-type]

    def view(c):
        return {"id": c.id, "ordinal": c.ordinal, "text": c.text, "meta": c.meta}

    return {"document": {k: getattr(doc, k) for k in ("id", "title", "path", "doc_type", "language", "mtime",
                                                       "indexed_at", "chunk_count")} if doc else None,
            "chunk": view(ch),
            "before": [view(c) for c in near if c.ordinal < ch.ordinal],
            "after": [view(c) for c in near if c.ordinal > ch.ordinal]}


# --------------------------------------------------------------- memory --- #
class ProposalIn(BaseModel):
    content: str
    tags: list[str] = []
    session_id: str = ""
    source_client: str = ""


@router.post("/memory/proposals")
async def propose_memory(body: ProposalIn, user: Principal = Depends(require_engineer),
                         session: AsyncSession = Depends(get_session)):
    if len(body.content.strip()) < 20:
        raise HTTPException(400, "too short to be an insight")
    p = MemoryProposal(submitted_by=user.username, content=body.content[:8000], tags=body.tags[:10],
                       session_id=body.session_id, source_client=body.source_client)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    await get_bus().publish("memory.proposed", {"id": p.id, "by": user.username})
    return p


@router.get("/memory/proposals")
async def list_proposals(status: ProposalStatus = ProposalStatus.pending, _: Principal = Depends(current_user),
                         session: AsyncSession = Depends(get_session)):
    return (await session.exec(select(MemoryProposal).where(MemoryProposal.status == status)
                               .order_by(MemoryProposal.id.desc()))).all()  # type: ignore[union-attr]


class ReviewIn(BaseModel):
    note: str = ""
    content: str | None = None  # admin may edit before approving
    confidence: str | None = None  # verified | observed | hypothesis
    applies_to: list[str] | None = None


@router.post("/memory/proposals/{pid}/{decision}")
async def review_proposal(pid: int, decision: str, body: ReviewIn | None = None,
                          admin: Principal = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    p = await session.get(MemoryProposal, pid)
    if not p or p.status != ProposalStatus.pending:
        raise HTTPException(404, "no pending proposal")
    body = body or ReviewIn()
    if decision not in ("approve", "reject"):
        raise HTTPException(400, "approve | reject")
    from app.engine import learning

    p.status = ProposalStatus.approved if decision == "approve" else ProposalStatus.rejected
    p.reviewed_by, p.review_note, p.reviewed_at = admin.username, body.note, utcnow()
    if body.content:
        p.content = body.content
    if p.status == ProposalStatus.approved:
        try:
            learning.set_trust(p, body.confidence, body.applies_to)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not learning.tag_value(p.tags, "confidence"):  # items staged before trust tags existed
            learning.set_trust(p, learning.confidence_of(p))
    session.add(p)
    await session.commit()
    from app.engine import gaps

    await gaps.on_review(session, p.tags, p.status == ProposalStatus.approved, admin.username)
    if p.status == ProposalStatus.approved:
        await learning.index_item(session, p)
    await audit(session, admin.username, f"memory.{decision}", str(pid))
    return p


# ------------------------------------------------------------ knowledge --- #
class TeachIn(BaseModel):
    content: str
    kind: str = "fact"  # fact | procedure | preference | lesson
    tags: list[str] = []
    confidence: str = "observed"  # verified (checked on the system) | observed | hypothesis
    applies_to: list[str] = []  # e.g. ["DC2", "APIC 6.0"]; empty = everywhere


@router.post("/knowledge/teach")
async def teach(body: TeachIn, user: Principal = Depends(require_engineer),
                session: AsyncSession = Depends(get_session)):
    """Teach The Watcher something. It is staged for an admin to approve, like every other kind of learning."""
    from app.engine import learning

    if body.kind not in learning.KINDS:
        raise HTTPException(400, f"kind must be one of {', '.join(learning.KINDS)}")
    if body.confidence not in learning.CONFIDENCE:
        raise HTTPException(400, f"confidence must be one of {', '.join(learning.CONFIDENCE)}")
    try:
        p = await learning.stage(session, body.content, body.kind, "taught", user.username, body.tags,
                                 confidence=body.confidence, applies_to=body.applies_to)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await get_bus().publish("memory.proposed", {"id": p.id, "by": user.username})
    return p


@router.get("/knowledge/learned")
async def knowledge_learned(kind: str = "", _: Principal = Depends(current_user),
                            session: AsyncSession = Depends(get_session)):
    """What The Watcher has learned (approved), by kind and source, and how often answers used each item."""
    from app.engine import learning

    return await learning.learned(session, kind)


@router.get("/knowledge/gaps")
async def knowledge_gaps(status: str = "open", _: Principal = Depends(current_user),
                         session: AsyncSession = Depends(get_session)):
    """Questions The Watcher could not answer well, grouped and ranked by how often the team asked."""
    from sqlalchemy import func as sfunc

    from app.engine import gaps
    from app.models import KnowledgeGap

    if status not in ("open", "pending", "closed", "dismissed", "all"):
        raise HTTPException(400, "status: open | pending | closed | dismissed | all")
    counts = dict((await session.exec(select(KnowledgeGap.status, sfunc.count())
                                      .group_by(KnowledgeGap.status))).all())
    return {"gaps": [gaps.as_dict(g) for g in await gaps.top(session, status)], "counts": counts}


class TeachGapIn(BaseModel):
    content: str
    kind: str = "fact"


@router.post("/knowledge/gaps/{gid}/teach")
async def teach_gap(gid: int, body: TeachGapIn, user: Principal = Depends(require_engineer),
                    session: AsyncSession = Depends(get_session)):
    """Answer a gap. Staged for an admin like any learning; the gap closes when it is approved."""
    from app.engine import learning
    from app.models import KnowledgeGap

    g = await session.get(KnowledgeGap, gid)
    if g is None or g.status not in ("open", "pending"):
        raise HTTPException(404, "no open gap with that id")
    if body.kind not in learning.KINDS:
        raise HTTPException(400, f"kind must be one of {', '.join(learning.KINDS)}")
    content = f"Q: {g.question.strip()}\nA: {body.content.strip()}"
    try:
        if len(body.content.strip()) < learning.MIN_CHARS:
            raise ValueError(f"too short to be knowledge (at least {learning.MIN_CHARS} characters)")
        p = await learning.stage(session, content, body.kind, "taught", user.username, [f"gap:{gid}"])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    g.status, g.proposal_id = "pending", p.id
    session.add(g)
    await session.commit()
    await session.refresh(g)
    await audit(session, user.username, "knowledge.gap.teach", str(gid), proposal=p.id)
    await get_bus().publish("memory.proposed", {"id": p.id, "by": user.username})
    return {"gap": g, "proposal_id": p.id}


@router.post("/knowledge/gaps/{gid}/dismiss")
async def dismiss_gap(gid: int, admin: Principal = Depends(require_admin),
                      session: AsyncSession = Depends(get_session)):
    """Not a real gap (out of scope, small talk, already answered elsewhere)."""
    from app.models import KnowledgeGap

    g = await session.get(KnowledgeGap, gid)
    if g is None:
        raise HTTPException(404, "no such gap")
    g.status, g.closed_by, g.closed_at = "dismissed", admin.username, utcnow()
    session.add(g)
    await session.commit()
    await audit(session, admin.username, "knowledge.gap.dismiss", str(gid))
    return g


class RetireIn(BaseModel):
    note: str = ""


@router.post("/knowledge/{pid}/retire")
async def knowledge_retire(pid: int, body: RetireIn | None = None, admin: Principal = Depends(require_admin),
                           session: AsyncSession = Depends(get_session)):
    """Take a learned item out of the knowledge base when it is wrong or out of date."""
    from app.engine import learning

    p = await learning.retire(session, pid, admin.username, (body or RetireIn()).note)
    if not p:
        raise HTTPException(404, "no approved knowledge item with that id")
    await audit(session, admin.username, "knowledge.retire", str(pid))
    return p


class VerifyIn(BaseModel):
    confidence: str | None = None
    applies_to: list[str] | None = None
    note: str = ""


@router.post("/knowledge/{pid}/verify")
async def knowledge_verify(pid: int, body: VerifyIn | None = None, admin: Principal = Depends(require_admin),
                           session: AsyncSession = Depends(get_session)):
    """Re-checked and still true: resets its "to re-check" clock; optionally change confidence or scope."""
    from app.engine import learning

    body = body or VerifyIn()
    try:
        p = await learning.verify(session, pid, admin.username, body.confidence, body.applies_to, body.note)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not p:
        raise HTTPException(404, "no approved knowledge item with that id")
    await audit(session, admin.username, "knowledge.verify", str(pid), confidence=learning.confidence_of(p))
    return p


# ----------------------------------------------------------- procedures --- #
@router.get("/procedures")
async def procedures_list(_: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    """Approved procedures The Watcher can follow: runbooks from the share and taught procedures, parsed into
    steps marked check / change / escalate."""
    from app.engine import procedures

    return [p.as_dict() for p in await procedures.all_procedures(session)]


class InvestigationIn(BaseModel):
    procedure_id: str
    target: str = ""  # what to investigate, e.g. "border-leaf-201 eth1/49" or "vs-shop-web"


@router.post("/investigations")
async def start_investigation(body: InvestigationIn, bg: BackgroundTasks, user: Principal = Depends(current_user),
                              session: AsyncSession = Depends(get_session)):
    """Have The Watcher run a procedure's check steps as a read-only task; the report is a step checklist."""
    from app.engine import procedures

    p = next((x for x in await procedures.all_procedures(session) if x.id == body.procedure_id), None)
    if not p:
        raise HTTPException(404, "no such procedure")
    title = f"Investigate {body.target or 'the reported problem'} with {p.title.split()[0]}"
    detail = (f"Follow the procedure '{p.title}' (call follow_procedure with '{p.title.split()[0]}') for "
              f"{body.target or 'the current symptoms'}. Run every CHECK step and report the step checklist.")
    t = Task(title=title[:200], detail=detail, assignee="mamba", created_by=user.username)
    session.add(t)
    await session.commit()
    await session.refresh(t)
    await audit(session, user.username, "investigation.start", str(t.id), procedure=p.id, about=body.target)
    await get_bus().publish("task.created", {"id": t.id})
    bg.add_task(_run_mamba_task, t.id)
    return t


# ------------------------------------------------------------- watchers --- #
@router.get("/watchers")
async def watchers(_: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    rows = {w.id: w for w in (await session.exec(select(WatcherJob))).all()}
    return [rows.get(j) or WatcherJob(id=j, description=d) for j, (_, d) in JOBS.items()]


class WatcherPatch(BaseModel):
    enabled: bool


@router.patch("/watchers/{job_id}")
async def patch_watcher(job_id: str, body: WatcherPatch, admin: Principal = Depends(require_admin),
                        session: AsyncSession = Depends(get_session)):
    if job_id not in JOBS:
        raise HTTPException(404)
    w = await session.get(WatcherJob, job_id) or WatcherJob(id=job_id, description=JOBS[job_id][1])
    w.enabled = body.enabled
    session.add(w)
    await audit(session, admin.username, "watcher.toggle", job_id, enabled=body.enabled)
    return w


async def _worker_state() -> dict:
    """Is the scheduler process alive? It refreshes a heartbeat in Redis every 30 s."""
    if await get_bus()._r() is None:
        return {"worker": "unknown", "detail": "no Redis: jobs run only from Run now, inside the API"}
    beat = (await get_bus().get_state("worker")).get("worker")
    if not beat:
        return {"worker": "down", "detail": "no heartbeat for 90 s: the worker container is not running "
                "(docker compose ps worker; docker compose logs worker). Scheduled jobs are NOT running."}
    return {"worker": "up", "last_seen": beat.get("at"), "jobs": beat.get("jobs")}


@router.get("/watchers/status")
async def watchers_status(_: Principal = Depends(current_user)):
    return await _worker_state()


@router.post("/watchers/{job_id}/run")
async def run_watcher(job_id: str, bg: BackgroundTasks, admin: Principal = Depends(require_admin),
                      session: AsyncSession = Depends(get_session)):
    from app.jobs import run_job

    if job_id not in JOBS:
        raise HTTPException(404)
    state = await _worker_state()
    if state["worker"] == "up":
        r = await get_bus()._r()
        await r.rpush("mamba:commands", json.dumps({"run": job_id, "by": admin.username}))
        where = "worker"
    else:  # no worker to pick it up: run it here so Run now always runs
        bg.add_task(run_job, job_id, force=True, trigger="run_now", by=admin.username)
        where = "api"
    await audit(session, admin.username, "watcher.run", job_id, where=where)
    return {"queued": job_id, "runs_in": where, **state}


@router.get("/audit-log")
async def audit_log(limit: int = 200, _: Principal = Depends(require_admin),
                    session: AsyncSession = Depends(get_session)):
    return (await session.exec(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit))).all()  # type: ignore
