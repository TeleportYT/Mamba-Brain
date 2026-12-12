"""Runbook-guided investigations: The Watcher follows the team's approved procedures, step by step.

A procedure is either a runbook document from the team share (a path with a Runbooks folder, or a title that
starts with RB-) or an approved knowledge item of kind `procedure` (taught through the learning loop). Each
numbered step is classified:

  * check: something to read or look at. The Watcher runs it with its read-only tools and reports what it found.
  * change: anything that would modify a system (replace, disable, restart, delete, apply, ...). Never done:
    it is listed for a human, with the procedure's rollback.
  * escalate: hand over to another team, vendor or TAC. Listed for a human.

The answer is a checklist against the procedure, so the team sees exactly which steps were verified, what each
found (with citations) and what is left for a person.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import DocChunk, Document, MemoryProposal

CHANGE = re.compile(
    r"\b(replace|swap|disable|enable|shut|no shut|restart|reboot|reload|delete|remove|add|create|apply|deploy|"
    r"push|re-?seat|clear|reset|migrate|move|upgrade|downgrade|rollback|roll back|failover|set)\b|"
    r"(להחליף|לכבות|להפעיל|לאתחל|למחוק|להסיר|להוסיף|לשנות|להעביר|לשדרג)", re.I)
ESCALATE = re.compile(r"\b(escalate|open a (?:case|ticket)|call|page|contact|notify|TAC)\b|(להסלים|לפתוח קריאה)", re.I)
CHECK_FIRST = re.compile(r"^\s*(check|verify|look|find|confirm|review|compare|see|inspect|list|read|בדוק|לבדוק|"
                         r"לוודא|וודא|לאתר|השווה)\b", re.I)
STEP = re.compile(r"^\s*(?:step\s*)?(\d{1,2})[.):]\s+(.+)$", re.I)
SECTION = re.compile(r"^\s*(symptoms?|rollback|תסמינים|חזרה|רולבק)\s*:\s*(.*)$", re.I)


@dataclass
class Step:
    n: int
    text: str
    kind: str  # check | change | escalate


@dataclass
class Procedure:
    id: str  # doc:<document id> or knowledge:<proposal id>
    title: str
    source: str  # runbook | knowledge
    path: str
    symptoms: str = ""
    steps: list[Step] = field(default_factory=list)
    rollback: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify(text: str) -> str:
    if CHECK_FIRST.match(text):  # "Check whether a change ..." is still a check
        return "check"
    if ESCALATE.search(text):
        return "escalate"
    if CHANGE.search(text):
        return "change"
    return "check"


def parse(pid: str, title: str, text: str, source: str, path: str) -> Procedure:
    p = Procedure(pid, title, source, path)
    current: Step | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            current = None
            continue
        if m := SECTION.match(line):
            key = m.group(1).lower()
            if key.startswith(("symptom", "תסמינ")):
                p.symptoms = m.group(2).strip()
            else:
                p.rollback = m.group(2).strip()
            current = None
            continue
        if m := STEP.match(line):
            current = Step(int(m.group(1)), m.group(2).strip(), "check")
            p.steps.append(current)
        elif current is not None and not line.startswith(("RB-", "#")):
            current.text += " " + line  # a step wrapped over two lines
        elif p.symptoms and not p.steps and current is None and not line.startswith("RB-"):
            p.symptoms += " " + line
    for s in p.steps:
        s.kind = classify(s.text)
    return p


def _join_chunks(chunks: list[DocChunk]) -> str:
    """Rebuild a document's text from its overlapping chunks."""
    out = ""
    for c in sorted(chunks, key=lambda c: c.ordinal):
        t = c.text
        if out:
            k = min(len(out), len(t), 400)
            while k > 20 and not out.endswith(t[:k]):
                k -= 1
            t = t[k:] if k > 20 else "\n" + t
        out += t
    return out


def _is_runbook(d: Document) -> bool:
    p = d.path.replace("\\", "/").lower()
    return "/runbooks/" in p or (d.title or "").upper().startswith("RB-") or p.rsplit("/", 1)[-1].upper().startswith(
        "RB-")


async def all_procedures(session: AsyncSession) -> list[Procedure]:
    docs = (await session.exec(select(Document))).all()
    procs_kn = {f"memory://proposal/{m.id}": m for m in (await session.exec(select(MemoryProposal))).all()
                if "kind:procedure" in (m.tags or [])}
    out = []
    for d in docs:
        kn = procs_kn.get(d.path)
        if not (kn or _is_runbook(d)):
            continue
        chunks = (await session.exec(select(DocChunk).where(DocChunk.document_id == d.id))).all()
        text = _join_chunks(list(chunks))
        if kn:
            p = parse(f"knowledge:{kn.id}", text.splitlines()[0][:120] if text else d.title, text, "knowledge", d.path)
        else:
            title = next((ln.strip() for ln in text.splitlines() if ln.strip()), d.title)[:160]
            p = parse(f"doc:{d.id}", title, text, "runbook", d.path)
        if p.steps:
            out.append(p)
    return out


async def find(session: AsyncSession, query: str, k: int = 3) -> list[Procedure]:
    """The procedures that best match a symptom or a name: exact name match first, then semantic search."""
    from app.ingestion.embedder import search

    procs = await all_procedures(session)
    if not procs:
        return []
    q = query.strip().lower()
    named = [p for p in procs if q and (q in p.title.lower() or p.title.lower().split()[0] == q.split()[0])]
    if named:
        return named[:k]
    by_path = {p.path: p for p in procs}
    hits = await search(session, f"{query}", k=30)
    ranked: list[Procedure] = []
    for h in hits:
        p = by_path.get(h.path)
        if p and p not in ranked:
            ranked.append(p)
    return ranked[:k]


def render(p: Procedure) -> str:
    lines = [f"{p.title} ({'approved team procedure' if p.source == 'knowledge' else 'runbook'}: {p.path})"]
    if p.symptoms:
        lines.append(f"Symptoms: {p.symptoms}")
    mark = {"check": "CHECK (run it with your read-only tools)", "change": "CHANGE (do NOT do it: for a human)",
            "escalate": "ESCALATE (for a human)"}
    lines += [f"{s.n}. [{mark[s.kind]}] {s.text}" for s in p.steps]
    if p.rollback:
        lines.append(f"Rollback: {p.rollback}")
    return "\n".join(lines)
