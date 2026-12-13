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

Every item also carries how far to trust it, kept as tags like kind and source:
* `confidence:` verified (checked on the real system) | observed (seen once, or read in a doc) | hypothesis.
  Taught and feedback items start as observed, what The Watcher noticed itself as hypothesis. Never raised
  without someone saying so.
* `applies:` what it is true for: a site, a product and version, a system ("DC2", "APIC 6.0", "Avi 31.1").
  None means everywhere.
* `verified:` the date someone last confirmed it (approval counts as the first). Items not confirmed for
  MAMBA_KNOWLEDGE_STALE_DAYS are flagged "to re-check": never deleted, just shown, and The Watcher sees the date.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import Any

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.models import ChatTurn, Document, MemoryProposal, ProposalStatus

KINDS = ("fact", "procedure", "preference", "lesson")
CONFIDENCE = ("verified", "observed", "hypothesis")
DEFAULT_CONFIDENCE = {"watcher": "hypothesis"}  # everything else starts as observed
MAX_SCOPES = 4
SOURCES = ("taught", "watcher", "feedback", "client", "postmortem")
MIN_CHARS = 20
MAX_PER_ANSWER = 2
WATCHER = "the-watcher"


def tag_value(tags: list[str], key: str, default: str = "") -> str:
    for t in tags or []:
        if t.startswith(f"{key}:"):
            return t.split(":", 1)[1]
    return default


_TRUST_KEYS = ("kind:", "source:", "confidence:", "applies:", "verified:")


def clean_scopes(applies_to: list[str] | None) -> list[str]:
    out: list[str] = []
    for a in applies_to or []:
        a = " ".join(str(a).split())[:60]
        if a and a.lower() not in {x.lower() for x in out}:
            out.append(a)
    return out[:MAX_SCOPES]


def make_tags(kind: str, source: str, extra: list[str] | None = None, confidence: str = "",
              applies_to: list[str] | None = None) -> list[str]:
    kind = kind if kind in KINDS else "fact"
    confidence = confidence if confidence in CONFIDENCE else DEFAULT_CONFIDENCE.get(source, "observed")
    out = [f"kind:{kind}", f"source:{source}", f"confidence:{confidence}"]
    out += [f"applies:{a}" for a in clean_scopes(applies_to)]
    out += [t for t in (extra or []) if not t.startswith(_TRUST_KEYS)][:8]
    return out


def scopes(tags: list[str]) -> list[str]:
    return [t.split(":", 1)[1] for t in tags or [] if t.startswith("applies:")]


def confidence_of(p: MemoryProposal) -> str:
    return tag_value(p.tags, "confidence", DEFAULT_CONFIDENCE.get(tag_value(p.tags, "source"), "observed"))


def last_verified(p: MemoryProposal) -> date | None:
    v = tag_value(p.tags, "verified")
    try:
        return date.fromisoformat(v) if v else (p.reviewed_at.date() if p.reviewed_at else None)
    except ValueError:
        return p.reviewed_at.date() if p.reviewed_at else None


def is_stale(p: MemoryProposal, today: date | None = None) -> bool:
    lv = last_verified(p)
    days = get_settings().knowledge_stale_days
    return bool(days > 0 and lv and ((today or datetime.now(UTC).date()) - lv).days > days)


def index_meta(p: MemoryProposal) -> dict[str, Any]:
    """What travels with the indexed item, so evidence shows how far to trust it."""
    lv = last_verified(p)
    meta: dict[str, Any] = {"tags": p.tags, "kind": tag_value(p.tags, "kind", "fact"), "confidence": confidence_of(p)}
    if scopes(p.tags):
        meta["applies_to"] = ", ".join(scopes(p.tags))
    if lv:
        meta["last_verified"] = lv.isoformat() + (" (due for re-check)" if is_stale(p) else "")
    return meta


async def index_item(session: AsyncSession, p: MemoryProposal) -> None:
    """(Re)index an approved item as memory://proposal/<id>."""
    import hashlib

    from app.ingestion.embedder import upsert_document
    from app.ingestion.parsers import ParsedDoc, Section, detect_language

    parsed = ParsedDoc("memory", f"Team insight #{p.id} ({p.submitted_by})", [Section(p.content, index_meta(p))],
                       detect_language(p.content))
    path = f"memory://proposal/{p.id}"
    doc = (await session.exec(select(Document).where(Document.path == path))).first()
    digest = hashlib.sha256(p.content.encode()).hexdigest()
    if doc is None:
        doc = Document(path=path, sha256=digest, doc_type="memory")
    doc.sha256, doc.title, doc.language, doc.size_bytes = digest, parsed.title, parsed.language, len(p.content)
    await upsert_document(session, doc, parsed)


def set_trust(p: MemoryProposal, confidence: str | None = None, applies_to: list[str] | None = None,
              verified_on: date | None = None) -> None:
    """Change confidence, scope or the verified date in place (other tags untouched)."""
    if confidence is not None and confidence not in CONFIDENCE:
        raise ValueError(f"confidence must be one of {', '.join(CONFIDENCE)}")
    tags = list(p.tags or [])
    if confidence:
        tags = [t for t in tags if not t.startswith("confidence:")] + [f"confidence:{confidence}"]
    if applies_to is not None:
        tags = [t for t in tags if not t.startswith("applies:")] + [f"applies:{a}" for a in clean_scopes(applies_to)]
    if verified_on:
        tags = [t for t in tags if not t.startswith("verified:")] + [f"verified:{verified_on.isoformat()}"]
    p.tags = tags


async def verify(session: AsyncSession, pid: int, admin: str, confidence: str | None = None,
                 applies_to: list[str] | None = None, note: str = "") -> MemoryProposal | None:
    """Someone checked it and it still holds: bump the verified date (and optionally confidence or scope)."""
    p = await session.get(MemoryProposal, pid)
    if not p or p.status != ProposalStatus.approved:
        return None
    set_trust(p, confidence, applies_to, datetime.now(UTC).date())
    if note:
        p.review_note = f"{p.review_note}\n{datetime.now(UTC).date()} re-checked by {admin}: {note}".strip()
    session.add(p)
    await session.commit()
    await session.refresh(p)
    await index_item(session, p)
    return p


async def stale_items(session: AsyncSession, limit: int = 50) -> list[MemoryProposal]:
    items = (await session.exec(select(MemoryProposal).where(MemoryProposal.status == ProposalStatus.approved))).all()
    out = [p for p in items if is_stale(p)]
    out.sort(key=lambda p: last_verified(p) or date.min)
    return out[:limit]


async def stage(session: AsyncSession, content: str, kind: str, source: str, submitted_by: str,
                tags: list[str] | None = None, session_id: str = "", confidence: str = "",
                applies_to: list[str] | None = None) -> MemoryProposal:
    content = content.strip()
    if len(content) < MIN_CHARS:
        raise ValueError(f"too short to be knowledge (at least {MIN_CHARS} characters)")
    dup = (await session.exec(select(MemoryProposal).where(MemoryProposal.status == ProposalStatus.pending,
                                                           MemoryProposal.content == content[:8000]))).first()
    if dup:
        return dup
    p = MemoryProposal(submitted_by=submitted_by, content=content[:8000],
                       tags=make_tags(kind, source, tags, confidence, applies_to),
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
        lv = last_verified(p)
        out.append({"id": p.id, "kind": k, "source": tag_value(p.tags, "source", p.source_client or "client"),
                    "content": p.content, "tags": [t for t in p.tags if ":" not in t],
                    "confidence": confidence_of(p), "applies_to": scopes(p.tags),
                    "last_verified": lv.isoformat() if lv else None, "stale": is_stale(p),
                    "taught_by": p.submitted_by, "approved_by": p.reviewed_by,
                    "approved_at": p.reviewed_at.isoformat() if p.reviewed_at else None,
                    "used_in_answers": used.get(p.id or 0, 0)})
    by_kind = {k: sum(1 for x in out if x["kind"] == k) for k in KINDS}
    return {"items": out, "by_kind": by_kind, "pending": len(pending),
            "never_used": sum(1 for x in out if not x["used_in_answers"]),
            "stale": sum(1 for x in out if x["stale"]), "stale_days": get_settings().knowledge_stale_days,
            "by_confidence": {c: sum(1 for x in out if x["confidence"] == c) for c in CONFIDENCE}}


async def retire(session: AsyncSession, pid: int, admin: str, note: str = "") -> MemoryProposal | None:
    """Take an approved item out of the knowledge base (kept as rejected, with the reason, for the record)."""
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
