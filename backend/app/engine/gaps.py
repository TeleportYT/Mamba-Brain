"""Knowledge gaps: what The Watcher could not answer, so the team can teach it.

After every chat answer `observe()` looks for three signals:

* the verdict is Unverifiable
* the answer says the evidence or documentation is missing ("I couldn't find…", "not documented", "לא מצאתי")
* the engineer gives a thumbs down (incomplete, outdated, wrong fact)

Similar questions are grouped by their words, so the list shows what the team asks most. Anyone can teach a
gap: the text goes through the normal learning loop (staged, admin approves) tagged `gap:<id>`, and the gap
closes when an admin approves it. A failed answer (LLM or system unreachable) is not a gap: that's an outage.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import KnowledgeGap, utcnow

SIMILAR = 0.5  # word overlap (Jaccard) to count as the same question
MAX_TURNS = 10
MAX_ASKERS = 20
_VERDICT = re.compile(r"\*\*Verdict:\*\*\s*Unverifiable", re.I)
_MISSING = [re.compile(p, re.I) for p in (
    r"\b(no|not enough|insufficient|missing|lack of)\b[^.\n]{0,40}\b(evidence|documentation|docs?|"
    r"information|runbook|procedure|records?)\b",
    r"\b(could ?n[o']t|cannot|can't|unable to|did ?n[o']t|was not able to)\s+(find|locate)\b",
    r"\bnot (documented|in the (evidence|docs|documents|team docs|knowledge base))\b",
    r"\bI (do ?n[o']t|don't) (know|have (any|that|this)? ?(information|documentation|data))\b",
    r"(לא מצאתי|אין לי מידע|אין מידע|לא מתועד|חסר מידע|אין תיעוד|אין בתיעוד)",
)]
_WORD = re.compile(r"[a-z0-9][a-z0-9_./-]{2,}|[֐-׿]{3,}", re.I)
_STOP = {"the", "and", "for", "with", "what", "which", "who", "how", "when", "where", "why", "does", "did", "our",
         "are", "was", "were", "is", "can", "could", "should", "would", "you", "your", "this", "that", "there",
         "have", "has", "from", "about", "into", "any", "all", "use", "used", "using", "watcher", "please", "tell",
         "know", "need", "want", "של", "את", "על", "מה", "איך", "למה", "מתי", "איפה", "האם", "יש", "אין", "עם"}


def words(text: str) -> list[str]:
    return sorted({w.lower().strip("./-") for w in _WORD.findall(text or "")} - _STOP)


def _jaccard(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb) if sa and sb else 0.0


def detect(answer: str) -> tuple[str, str] | None:
    """(reason, what was missing) when the answer shows a gap, else None."""
    sentences = re.split(r"(?<=[.!?\n])\s+", answer or "")
    for pat in _MISSING:
        for s in sentences:
            if pat.search(s):
                reason = "unverifiable" if _VERDICT.search(answer) else "said_missing"
                return reason, s.strip()[:400]
    if _VERDICT.search(answer or ""):
        line = next((ln for ln in (answer or "").splitlines() if "Verdict" in ln), "")
        return "unverifiable", re.sub(r"\*\*Verdict:\*\*\s*Unverifiable[\s.:,—-]*", "", line).strip()[:400]
    return None


async def record(session: AsyncSession, question: str, reason: str, missing: str, asked_by: str,
                 turn_id: int | None = None) -> KnowledgeGap | None:
    """Add the question to the closest open gap, or start a new one. Short small talk is ignored."""
    ws = words(question)
    if len(ws) < 2:
        return None
    rows = (await session.exec(select(KnowledgeGap).where(KnowledgeGap.status.in_(("open", "pending"))))).all()  # type: ignore[attr-defined]
    best = max(rows, key=lambda g: _jaccard(ws, g.words), default=None)
    now = utcnow()
    if best is not None and _jaccard(ws, best.words) >= SIMILAR:
        g = best
        if not (turn_id and turn_id in g.turn_ids):  # the same answer flagged twice counts once
            g.times += 1
        g.last_seen = now
        if asked_by and asked_by not in g.asked_by:
            g.asked_by = [*g.asked_by, asked_by][:MAX_ASKERS]
        if turn_id and turn_id not in g.turn_ids:
            g.turn_ids = [*g.turn_ids, turn_id][-MAX_TURNS:]
        if missing and not g.missing:
            g.missing = missing
        if reason == "thumbs_down" or not g.reason:
            g.reason = reason
    else:
        g = KnowledgeGap(question=question.strip()[:2000], words=ws, reason=reason, missing=missing,
                         asked_by=[asked_by] if asked_by else [], turn_ids=[turn_id] if turn_id else [],
                         first_seen=now, last_seen=now)
    session.add(g)
    await session.commit()
    await session.refresh(g)
    return g


async def observe(session: AsyncSession, question: str, answer: str, asked_by: str, turn_id: int | None,
                  error: str = "") -> KnowledgeGap | None:
    """Called after every chat answer. Never raises: a gap log must not break an answer."""
    if error or not answer.strip():
        return None
    try:
        hit = detect(answer)
        if hit is None:
            return None
        return await record(session, question, hit[0], hit[1], asked_by, turn_id)
    except Exception:  # pragma: no cover - defensive
        import logging

        logging.getLogger("mamba.gaps").exception("gap log failed")
        await session.rollback()
        return None


def gap_id(tags: list[str]) -> int | None:
    for t in tags or []:
        if t.startswith("gap:") and t[4:].isdigit():
            return int(t[4:])
    return None


async def on_review(session: AsyncSession, tags: list[str], approved: bool, admin: str) -> None:
    """An admin approved or rejected knowledge taught for a gap: close it, or open it again."""
    gid = gap_id(tags)
    g = await session.get(KnowledgeGap, gid) if gid else None
    if g is None or g.status not in ("pending", "open"):
        return
    if approved:
        g.status, g.closed_by, g.closed_at = "closed", admin, utcnow()
    else:
        g.status, g.proposal_id = "open", None
    session.add(g)
    await session.commit()


def as_dict(g: KnowledgeGap) -> dict[str, Any]:
    d = g.model_dump(exclude={"words"})
    d["askers"] = len(g.asked_by)
    return d


async def top(session: AsyncSession, status: str = "open", limit: int = 50) -> list[KnowledgeGap]:
    q = select(KnowledgeGap)
    if status != "all":
        q = q.where(KnowledgeGap.status == status)
    rows = (await session.exec(q)).all()

    def last(g: KnowledgeGap) -> datetime:
        return g.last_seen if g.last_seen.tzinfo else g.last_seen.replace(tzinfo=UTC)

    return sorted(rows, key=lambda g: (-g.times, -len(g.asked_by), -last(g).timestamp()))[:limit]


async def seed_demo(session: AsyncSession) -> int:
    """Demo/simulator only: a few synthetic gaps so the Knowledge drawer shows what this looks like."""
    if (await session.exec(select(KnowledgeGap))).first():
        return 0
    from datetime import timedelta

    now = utcnow()
    rows = [
        ("What is the NTP server for the DC1 fabric?", "unverifiable", "No NTP settings in the team docs or the "
         "APIC data I can read.", ["engineer", "engineer.b", "admin.vivien"], 5, 2),
        ("Who do we call for DR site power problems after hours?", "said_missing", "I couldn't find an escalation "
         "list for facilities.", ["engineer.b"], 2, 26),
        ("What is the agreed order for failing over the payments VIP to DC2?", "thumbs_down", "", ["engineer"], 1, 50),
    ]
    for q, reason, missing, who, times, hours in rows:
        session.add(KnowledgeGap(question=q, words=words(q), reason=reason, missing=missing, asked_by=who, times=times,
                                 first_seen=now - timedelta(days=9), last_seen=now - timedelta(hours=hours)))
    await session.commit()
    return len(rows)
