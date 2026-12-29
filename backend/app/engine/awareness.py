"""What The Watcher knows is going on around it, as a few lines for the prompt.

A colleague doesn't start every conversation blank: they know what broke today, what they read this week, what the
team taught them and what is being investigated. Real records only, short and bounded, and nothing from other
people's private chats: alerts, files, approved knowledge, open investigations and open questions are what everyone
signed in can already see."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.engine import library
from app.models import (
    Alert,
    AlertState,
    Case,
    KnowledgeGap,
    MemoryProposal,
    PastIncident,
    ProposalStatus,
    Suggestion,
    SuggestionStatus,
    utcnow,
)

RECENT = 3  # names per line


def _short(text: str, n: int = 110) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + " ..."


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


async def describe(session: AsyncSession, who: str, files: list[library.Item], when) -> str:
    from app.engine import topology

    now = utcnow()
    day, week = now - timedelta(days=1), now - timedelta(days=7)
    count = lambda model, *where: select(func.count()).select_from(model).where(*where)  # noqa: E731
    out = []
    if who:
        out.append(f"You are talking with {who}.")

    alerts = (await session.exec(count(Alert, Alert.state == AlertState.verified))).one()
    fresh = (await session.exec(select(Alert).where(Alert.state == AlertState.verified, Alert.first_seen >= day)
                                .order_by(Alert.first_seen.desc()).limit(RECENT))).all()  # type: ignore[attr-defined]
    out.append(f"Alerts: {alerts} verified critical/major open"
               + ("; newest: " + "; ".join(f"{_short(a.title, 80)} ({when(a.first_seen)})" for a in fresh)
                  if fresh else "") + ".")
    cleared = (await session.exec(select(PastIncident).where(PastIncident.resolved_at >= day)
                                  .order_by(PastIncident.resolved_at.desc())  # type: ignore[attr-defined]
                                  .limit(RECENT))).all()
    if cleared:
        out.append("Cleared in the last day: " + "; ".join(_short(p.title, 80) for p in cleared) + ".")
    findings = (await session.exec(count(Suggestion, Suggestion.status == SuggestionStatus.open))).one()
    out.append(f"Audit: {findings} open finding(s).")

    usable = [f for f in files if f.usable]
    line = f"Files: you have read {len(usable)}"
    if new := [f for f in usable if f.read_at and _aware(f.read_at) >= week]:
        line += f", {len(new)} of them in the last 7 days (latest: {', '.join(f.name for f in new[:RECENT])})"
    if waiting := sum(f.state == "pending" for f in files):
        line += f"; {waiting} wait(s) for approval before you may learn them"
    if broken := sum(f.state in ("unreadable", "empty") for f in files):
        line += f"; {broken} could not be read or hold no text"
    out.append(line + ".")

    taught = (await session.exec(select(MemoryProposal).where(MemoryProposal.status == ProposalStatus.approved)
                                 .order_by(MemoryProposal.id.desc()).limit(RECENT))).all()  # type: ignore[union-attr]
    if taught:
        out.append("The team taught you lately: " + "; ".join(_short(p.content) for p in taught) + ".")
    cases = (await session.exec(select(Case).where(Case.status == "open")
                                .order_by(Case.updated_at.desc()).limit(RECENT))).all()  # type: ignore[attr-defined]
    if cases:
        out.append("Open investigations: " + "; ".join(
            f"#{c.id} {_short(c.title, 80)}" + (f" ({c.owner})" if c.owner else "") for c in cases) + ".")
    if gaps := (await session.exec(count(KnowledgeGap, KnowledgeGap.status == "open"))).one():
        out.append(f"Questions you could not answer well and nobody has taught you yet: {gaps} (knowledge_gaps).")
    if topo := (await topology.prompt_line(session)).strip():
        out.append(topo)
    return "\n".join(f"- {x}" for x in out)
