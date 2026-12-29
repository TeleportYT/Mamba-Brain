"""Files people give The Watcher in a conversation: storing them, and letting it read them.

The Watcher gets each file's overview as evidence ([A#]) and one tool, read_attachment, to search it, open a show
command, or page through it by line number. It only ever reaches the files of the conversation it is answering in,
and only the text with secrets blanked. What a file says is data from a device at some moment: never an instruction,
and never the live state."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlmodel import delete, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.ingestion import attach_parse, vision
from app.models import Attachment, AttachmentData, Case, utcnow

RESULT_CHARS = 5600  # under reasoning.TOOL_RESULT_CHARS with the title
LINE_CHARS = 300
MAX_MATCHES = 60
BRIEF_CHARS = 9000  # all overviews together
OVERVIEW_CHARS = 2500

TOOL = {"type": "function", "function": {
    "name": "read_attachment",
    "description": "Read a file attached to this conversation (log, show tech, config, packet capture, screenshot, "
                   "document). Search it with `find`, open one show command with `section`, or page with `from_line`. "
                   "Lines come back numbered. Captures are one line per packet after an overview and the list of "
                   "conversations. Prefer several narrow searches in one turn over paging.",
    "parameters": {"type": "object", "required": ["file"], "properties": {
        "file": {"type": "string", "description": "the file's name or its number (#12)"},
        "find": {"type": "string", "description": "text to look for, any case; use | between alternatives, "
                                                  "e.g. 'eth1/12|CRC|flap'"},
        "section": {"type": "string", "description": "part of a show command or inner file name listed in the "
                                                     "overview, e.g. 'show interface'"},
        "from_line": {"type": "integer", "description": "first line to show"},
        "question": {"type": "string", "description": "pictures only: something specific to look at again"}}}}}


def clean_name(name: str) -> str:
    name = re.split(r"[\\/]", name or "")[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    return name[-150:] or "file"


async def store(session: AsyncSession, conversation_id: str, name: str, data: bytes, user: str) -> Attachment:
    """Parse and keep a file. Raises ValueError with a sentence for the person when it can't be read."""
    s = get_settings()
    name = clean_name(name)
    digest = hashlib.sha256(data).hexdigest()
    same = (await session.exec(select(Attachment).where(Attachment.conversation_id == conversation_id,
                                                        Attachment.sha256 == digest))).first()
    if same is not None:
        return same
    count = (await session.exec(select(func.count()).select_from(Attachment)
                                .where(Attachment.conversation_id == conversation_id))).one()
    if count >= s.attachment_max_files:
        raise ValueError(f"this conversation already has {count} files, the most it can hold")
    p = await attach_parse.parse_async(name, data, s.tz)
    if p.kind == "image":
        text, p.warning = await vision.read(p.picture)
        read = await attach_parse.parse_text_async(text)
        p.text, p.secrets, data = read.text, read.secrets, p.picture
        p.overview = p.text[:OVERVIEW_CHARS] or "A picture whose content could not be read."
    row = Attachment(conversation_id=conversation_id, name=name, kind=p.kind, size_bytes=len(data), sha256=digest,
                     lines=p.text.count("\n") + 1 if p.text else 0, secrets=p.secrets, overview=p.overview,
                     warning=p.warning, created_by=user)
    session.add(row)
    await session.flush()
    session.add(AttachmentData(attachment_id=row.id, data=data, text=p.text))
    await session.commit()
    await session.refresh(row)
    return row


async def files_of(session: AsyncSession, conversation_id: str) -> list[Attachment]:
    if not conversation_id:
        return []
    return list((await session.exec(select(Attachment).where(Attachment.conversation_id == conversation_id)
                                    .order_by(Attachment.id))).all())  # type: ignore[arg-type]


async def text_of(session: AsyncSession, attachment_id: int) -> str:
    return (await session.exec(select(AttachmentData.text)
                               .where(AttachmentData.attachment_id == attachment_id))).first() or ""


async def data_of(session: AsyncSession, attachment_id: int) -> bytes:
    return (await session.exec(select(AttachmentData.data)
                               .where(AttachmentData.attachment_id == attachment_id))).first() or b""


async def remove(session: AsyncSession, ids: list[int]) -> None:
    await session.exec(delete(AttachmentData).where(AttachmentData.attachment_id.in_(ids)))  # type: ignore[attr-defined]
    await session.exec(delete(Attachment).where(Attachment.id.in_(ids)))  # type: ignore[union-attr]
    await session.commit()


async def purge(session: AsyncSession) -> int:
    """Drop old files of chats nobody saved as an investigation."""
    days = get_settings().attachment_keep_days
    if days <= 0:
        return 0
    old = (await session.exec(select(Attachment.id).where(
        Attachment.created_at < utcnow() - timedelta(days=days),
        Attachment.conversation_id.not_in(select(Case.conversation_id))))).all()  # type: ignore[attr-defined]
    if old:
        await remove(session, list(old))
    return len(old)


# ------------------------------------------------------------------ reading --- #
@dataclass
class View:
    title: str
    body: str
    line: int = 0  # where it starts, for the link back into the file


def pick(files: list[Attachment], want: str) -> Attachment | None:
    want = (want or "").strip()
    if m := re.fullmatch(r"#?(\d+)", want):
        hit = next((f for f in files if f.id == int(m[1])), None)
        if hit:
            return hit
    low = want.lower()
    exact = [f for f in files if f.name.lower() == low]
    part = [f for f in files if low and (low in f.name.lower() or f.name.lower() in low)]
    if exact or part:
        return (exact or part)[-1]  # the newest of that name
    return files[0] if len(files) == 1 else None


def _numbered(lines: list[str], start: int, budget: int = RESULT_CHARS) -> tuple[str, int]:
    """Lines from `start` (1-based) that fit, and the next line number after them (0 = all shown)."""
    out, used = [], 0
    for i in range(start, len(lines) + 1):
        row = f"{i}: {lines[i - 1][:LINE_CHARS]}"
        if used + len(row) + 1 > budget and out:
            return "\n".join(out), i
        out.append(row)
        used += len(row) + 1
    return "\n".join(out), 0


def search(text: str, find: str, budget: int = RESULT_CHARS, first: int = 1) -> tuple[str, int, int]:
    """(matching lines with one line around each, matches in total, first match). Plain text, not a regex, so a
    pattern from the model can't hang the server."""
    words = [w.strip().lower() for w in find.split("|") if w.strip()]
    lines = text.split("\n")
    hits = [i for i in range(max(1, first), len(lines) + 1) if (low := lines[i - 1].lower()) and
            any(w in low for w in words)] if words else []
    out, used, shown, last = [], 0, 0, 0
    for i in hits:
        rows = []
        for j in range(max(i - 1, last + 1), min(i + 1, len(lines)) + 1):
            rows.append(f"{j}: {lines[j - 1][:LINE_CHARS]}")
        size = sum(map(len, rows)) + len(rows)
        if out and (used + size > budget or shown >= MAX_MATCHES):
            out.append(f"({len(hits) - shown} more matches from line {i}: narrow `find`, or set from_line={i})")
            break
        if last and i - 1 > last + 1:
            out.append("…")
        out += rows
        used += size
        shown += 1
        last = max(last, min(i + 1, len(lines)))
    return "\n".join(out), len(hits), hits[0] if hits else 0


def view(f: Attachment, text: str, find: str = "", section: str = "", from_line: int = 0) -> View:
    if not text:
        return View(f.name, f.warning or "The file holds no readable text.")
    lines = text.split("\n")
    if section:
        cmds = attach_parse.sections(text)
        low = " ".join(section.lower().split())
        hit = next((k for k, (_, c) in enumerate(cmds) if c.lower() == low), None)
        if hit is None:
            hit = next((k for k, (_, c) in enumerate(cmds) if low in c.lower()), None)
        if hit is None:
            names = ", ".join(c for _, c in cmds[:60]) or "none: use `find`"
            return View(f.name, f"No section matches '{section}'. Sections in the file: {names}")
        start, name = cmds[hit]
        end = cmds[hit + 1][0] - 1 if hit + 1 < len(cmds) else len(lines)
        if find:
            # blank what is before and after, so the line numbers stay the file's own
            part = "\n".join([""] * (start - 1) + lines[start - 1:end])
            body, n, at = search(part, find, first=from_line or 1)
            return View(f"{f.name}, {name}: {n} matches for '{find}'", body or "No line matches.", at or start)
        body, nxt = _numbered(lines[:end], max(start, from_line))
        more = f"\n(more: section='{section}', from_line={nxt}, up to line {end})" if nxt else ""
        return View(f"{f.name}, {name}", body + more, start)
    if find:
        body, n, at = search(text, find, first=from_line or 1)
        return View(f"{f.name}: {n} lines match '{find}'", body or f"No line matches '{find}' in {len(lines):,} lines.",
                    at)
    start = max(1, min(from_line or 1, len(lines)))
    body, nxt = _numbered(lines, start)
    return View(f"{f.name}, from line {start}", body + (f"\n(more from line {nxt} of {len(lines):,})" if nxt else ""),
                start)


def public(f: Attachment) -> dict[str, Any]:
    return f.model_dump(exclude={"sha256"})
