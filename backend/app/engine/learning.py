"""How The Watcher learns, always through a human: nothing becomes team knowledge without an admin's approval.

Three ways in, all staged as pending MemoryProposals (kind and source are kept as tags, `kind:...`,
`source:...`, so no schema change is needed):

* taught: an engineer teaches it a fact, a procedure, a preference or a lesson (POST /api/knowledge/teach)
* watcher: The Watcher itself proposes something a colleague told it in a conversation, with the tool
  `propose_learning` (at most a couple per answer, quoted with who said it and why it matters)
* feedback: a thumbs-down correction (app/api/feedback.py)

Approved items are indexed as documents (memory://proposal/<id>) and retrieved like any team document.
GET /api/knowledge/learned shows what it has learned, from whom, and how often answers have used each item,
so stale or wrong knowledge is visible and can be retired.
"""

from __future__ import annotations

import re
from typing import Any

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import ChatTurn, Document, MemoryProposal, ProposalStatus

KINDS = ("fact", "procedure", "preference", "lesson")
SOURCES = ("taught", "watcher", "feedback", "client")
MIN_CHARS = 20
MAX_PER_ANSWER = 2
WATCHER = "the-watcher"


def tag_value(tags: list[str], key: str, default: str = "") -> str:
    for t in tags or []:
        if t.startswith(f"{key}:"):
            return t.split(":", 1)[1]
    return default


def make_tags(kind: str, source: str, extra: list[str] | None = None) -> list[str]:
    kind = kind if kind in KINDS else "fact"
    out = [f"kind:{kind}", f"source:{source}"]
    out += [t for t in (extra or []) if not t.startswith(("kind:", "source:"))][:8]
    return out


async def stage(session: AsyncSession, content: str, kind: str, source: str, submitted_by: str,
                tags: list[str] | None = None, session_id: str = "") -> MemoryProposal:
    content = content.strip()
    if len(content) < MIN_CHARS:
        raise ValueError(f"too short to be knowledge (at least {MIN_CHARS} characters)")
    dup = (await session.exec(select(MemoryProposal).where(MemoryProposal.status == ProposalStatus.pending,
                                                           MemoryProposal.content == content[:8000]))).first()
    if dup:
        return dup
    p = MemoryProposal(submitted_by=submitted_by, content=content[:8000], tags=make_tags(kind, source, tags),
                       session_id=session_id, source_client=source)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


_PROPOSAL_PATH = re.compile(r"^memory://proposal/(\d+)$")


async def usage_counts(session: AsyncSession) -> dict[int, int]:
    """How many saved answers cited each approved knowledge item."""
    counts: dict[int, int] = {}
    rows = (await session.exec(select(ChatTurn).where(ChatTurn.role == "assistant"))).all()
    for t in rows:
        seen = set()
        for c in t.citations or []:
            m = _PROPOSAL_PATH.match(str((c.get("source") or {}).get("path", "")) if isinstance(c, dict) else "")
            if m and m.group(1) not in seen:
                seen.add(m.group(1))
                counts[int(m.group(1))] = counts.get(int(m.group(1)), 0) + 1
    return counts


async def learned(session: AsyncSession, kind: str = "") -> dict[str, Any]:
    items = (await session.exec(select(MemoryProposal).where(MemoryProposal.status == ProposalStatus.approved)
                                .order_by(MemoryProposal.id.desc()))).all()  # type: ignore[union-attr]
    used = await usage_counts(session)
    pending = (await session.exec(select(MemoryProposal).where(MemoryProposal.status == ProposalStatus.pending))).all()
    out = []
    for p in items:
        k = tag_value(p.tags, "kind", "fact")
        if kind and k != kind:
            continue
        out.append({"id": p.id, "kind": k, "source": tag_value(p.tags, "source", p.source_client or "client"),
                    "content": p.content, "tags": [t for t in p.tags if ":" not in t],
                    "taught_by": p.submitted_by, "approved_by": p.reviewed_by,
                    "approved_at": p.reviewed_at.isoformat() if p.reviewed_at else None,
                    "used_in_answers": used.get(p.id or 0, 0)})
    by_kind = {k: sum(1 for x in out if x["kind"] == k) for k in KINDS}
    return {"items": out, "by_kind": by_kind, "pending": len(pending),
            "never_used": sum(1 for x in out if not x["used_in_answers"])}


async def retire(session: AsyncSession, pid: int, admin: str, note: str = "") -> MemoryProposal | None:
    """Take an approved item out of the knowledge base (kept as rejected, with the reason, for the record)."""
    from datetime import UTC, datetime

    p = await session.get(MemoryProposal, pid)
    if not p or p.status != ProposalStatus.approved:
        return None
    doc = (await session.exec(select(Document).where(Document.path == f"memory://proposal/{pid}"))).first()
    if doc:
        from sqlmodel import delete

        from app.models import DocChunk

        await session.exec(delete(DocChunk).where(DocChunk.document_id == doc.id))  # type: ignore[arg-type]
        await session.delete(doc)
    p.status, p.reviewed_by, p.reviewed_at = ProposalStatus.rejected, admin, datetime.now(UTC)
    p.review_note = f"retired: {note}".strip()
    session.add(p)
    await session.commit()
    return p
