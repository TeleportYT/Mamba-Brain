"""What The Watcher has read, by name: finding a file somebody mentions, and opening it.

Search works on what files *say*. People ask about files by what they are *called* ("what did you learn from the
storage migration plan?"), and a file rarely repeats its own name in its text, so search alone answered such
questions with whatever else was near. This module knows the same list the Brain page shows, including files that
are known but not usable (unreadable, no text, waiting for approval), so the answer can say which it is.
"""

from __future__ import annotations

import asyncio
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import DocChunk, DocReview, Document

READ_CHARS = 5000  # passages per call, under reasoning.TOOL_RESULT_CHARS with titles and the outline
OUTLINE_CHARS = 600
PRELOAD_CHARS = 3200  # per question: enough to answer most "what does it say" without another model round
COSINE_MAX = 800  # above this many passages a file is searched by words only
LIST_MAX = 40

TOOLS: list[tuple[str, str, dict]] = [
    ("team_files", "The files you have read (what the Brain page shows): find one by its name, title or folder, or "
     "list the latest. Says when each was read, how much is in it, and which are known but not usable (unreadable, "
     "empty, waiting for approval). Use when someone mentions a file or asks what you know, read or learned.",
     {"type": "object", "required": [], "properties": {
         "name": {"type": "string", "description": "file name, title or part of one, any language; empty = overview"},
         "folder": {"type": "string", "description": "folder or source name substring"}}}),
    ("read_team_file", "Open a file you have read, by name or number, and read it: from the start, from a part, or "
     "only the passages that contain `find`. Use to say what a file contains, summarise it, or look something up "
     "inside it. search_team_docs searches across all files; this one stays in the file.",
     {"type": "object", "required": ["file"], "properties": {
         "file": {"type": "string", "description": "the file's name, title or number (#12)"},
         "find": {"type": "string", "description": "text to look for, any case; use | between alternatives"},
         "part": {"type": "integer", "description": "first part to show (parts are numbered in the outline)"}}}),
]


@dataclass
class Item:
    id: int | None  # Document id; None = only in the approval queue
    name: str  # file name
    title: str
    path: str
    where: str  # "Team share / Runbooks", as the Brain page shows it
    doc_type: str = ""
    parts: int = 0
    read_at: datetime | None = None
    state: str = "read"  # read | unreadable | empty | pending | rejected
    note: str = ""

    @property
    def label(self) -> str:
        return self.name if self.title in ("", self.name, stem(self.name)) else f"{self.name} ({self.title})"

    @property
    def usable(self) -> bool:
        return self.parts > 0


_EXT = re.compile(r"\.[a-z]{2,5}$", re.I)


def stem(name: str) -> str:
    return _EXT.sub("", name)


def _file_name(path: str, title: str) -> str:
    last = re.split(r"[\\/]", path)[-1]
    return title or last if "?" in last or not last else last  # a Confluence page: its address says nothing


def _where(source: str, folders: list[str]) -> str:
    """The place the Brain page shows. A file outside every source is just in its folder, not in "Other"."""
    return " / ".join(folders if source == "Other" and folders else [source, *folders])


async def catalog(session: AsyncSession) -> list[Item]:
    """Every file The Watcher knows of, newest first. Taught facts are not files and are left out."""
    from app import knowledge_sources as ks
    from app.api.brain_map import _placer

    try:
        place = _placer(await ks.load_rows(session))
    except Exception:  # an older table layout: place files by their own folder
        place = _placer([])
    waiting = await session.exec(select(DocReview.path, DocReview.status, DocReview.title, DocReview.doc_type,
                                        DocReview.first_seen).where(DocReview.status != "approved"))
    reviews = {r.path: r for r in waiting.all()}  # never the previews: a first scan can queue thousands of files
    out: list[Item] = []
    seen = set()
    for d in (await session.exec(select(Document).order_by(Document.indexed_at.desc()))).all():  # type: ignore[attr-defined]
        if d.doc_type == "memory" or d.path.startswith("memory:"):
            continue
        seen.add(d.path)
        where = _where(*place(d.path, d.doc_type))
        it = Item(d.id, _file_name(d.path, d.title), d.title, d.path, where, d.doc_type,
                  d.chunk_count, d.indexed_at)
        if d.error:
            it.note = f"the last attempt to read it failed: {d.error[:160]}"
        if not d.chunk_count:
            it.state = "unreadable" if d.error else "empty"
            it.note = it.note or "no readable text was found in it"
        if (rv := reviews.get(d.path)) and rv.status == "pending":
            it.note = "; ".join(x for x in (it.note, "a newer version is waiting for approval") if x)
        out.append(it)
    for path, rv in reviews.items():
        if path in seen:
            continue
        where = _where(*place(path, rv.doc_type))
        note = ("waiting for an admin to approve it on the Sources page, so it is not learned yet"
                if rv.status == "pending" else "an admin turned it down, so it was not learned")
        out.append(Item(None, _file_name(path, rv.title), rv.title, path, where, rv.doc_type, 0,
                        rv.first_seen, rv.status, note))
    return out


# ----------------------------------------------------------------- names --- #
_TOKEN = re.compile(r"[^\W_]+")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
_HEB = re.compile(r"^[\u05d0-\u05ea]")
_NUMBER = re.compile(r"^v?\d+$")
_STOP = frozenset("""a an and are about any as at be by can did do does for from has have how i in is it its me my of on
or our please that the there this to was we what when where which who why with you your tell know read learn learned
file files doc docs document documents brain say says watcher
את של על עם זה זו מה איך למה האם יש אין אני אתה הוא היא לא כן או גם כי אם קובץ הקובץ קבצים מסמך המסמך מסמכים""".split())
_ABOUT_A_FILE = re.compile(
    r"\b(files?|docs?|documents?|runbook|guide|pdf|docx?|pptx?|xlsx?|vsdx?|brain|you\b[^.?!]{0,30}\b(read|learn(ed|t)?))\b|"
    r"\.(txt|md|csv|json|ya?ml|cfg|log|pdf|docx?|pptx?|xlsx?|vsdx?|html?)\b|"
    r"קובץ|קבצים|מסמך|מסמכים|מצגת|נוהל|קראת|למדת|כתוב ב", re.I)


def tokens(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN.findall(_CAMEL.sub(" ", text or ""))]


def _forms(tok: str) -> set[str]:
    """A word and its light variants: Hebrew glues "the/in/of" to the word, English adds a plural s."""
    out = {tok}
    if _HEB.match(tok):
        t = tok
        for _ in range(2):
            if len(t) >= 4 and t[0] in "והבלמשכ":
                t = t[1:]
                out.add(t)
    elif len(tok) > 4 and tok.endswith("s"):
        out.add(tok[:-1])
    return out


def _names(it: Item) -> list[list[str]]:
    return [n for n in (tokens(stem(it.name)), tokens(it.title)) if n]


@dataclass
class Match:
    item: Item
    cover: float  # how much of the file's name the text holds, 0..1 (rare words count more)
    explicit: bool = False  # the whole name is there, or the text is clearly about a file
    words: int = 0  # words of the name the text holds, numbers aside


def match(items: Iterable[Item], text: str) -> list[Match]:
    """Files whose name or title shares words with `text`, best first."""
    items = list(items)
    said = tokens(text)
    have = set().union(*(_forms(t) for t in said if t not in _STOP)) if said else set()
    if not have:
        return []
    joined = f" {' '.join(said)} "
    df: Counter[str] = Counter()
    for it in items:
        df.update(set().union(*(_forms(t) for n in _names(it) for t in n), set()))

    def weight(t: str) -> float:
        w = math.log(1 + len(items) / max(1, df[t]))
        return w * 0.3 if _NUMBER.match(t) else w  # "v3 2" tells versions apart, but nobody has to say it

    out = []
    for it in items:
        cover, words, whole = 0.0, 0, False
        for n in _names(it):
            useful = [t for t in dict.fromkeys(n) if t not in _STOP]
            hit = [t for t in useful if _forms(t) & have]
            total = sum(weight(t) for t in useful)
            c = sum(weight(t) for t in hit) / total if total else 0.0
            real = sum(1 for t in hit if not _NUMBER.match(t))
            if (c, real) > (cover, words):
                cover, words = c, real
            whole = whole or (len(useful) >= 2 and f" {' '.join(n)} " in joined)
        if whole or words:
            folder = {f for t in tokens(it.where) for f in _forms(t)} & have
            out.append((Match(it, cover, whole, words), words, len(folder)))
    out.sort(key=lambda x: (x[0].explicit, x[0].cover, x[1], x[2], x[0].item.usable), reverse=True)
    return [m for m, _, _ in out]


def named_in(items: list[Item], question: str, limit: int = 4) -> list[Match]:
    """The files a question seems to be about. Strict on purpose: a wrong guess pulls the answer off course."""
    about = bool(_ABOUT_A_FILE.search(question))
    out = []
    for m in match(items, question):
        if m.explicit or (m.cover >= 0.6 and (m.words >= 2 or about)) or (about and m.cover >= 0.4):
            m.explicit = m.explicit or about or (m.words >= 3 and m.cover >= 0.85)
            out.append(m)
    if out and out[0].cover >= 0.8:  # a clear winner: near misses would only distract
        out = [m for m in out if m.cover >= out[0].cover * 0.75]
    return out[:limit]


def pick(items: list[Item], want: str) -> tuple[Item | None, list[Item]]:
    """(the file meant, or None; what else it could be)."""
    want = (want or "").strip().strip("\"'`")
    if m := re.fullmatch(r"#?(\d+)", want):
        hit = next((i for i in items if i.id == int(m[1])), None)
        if hit:
            return hit, []
    low = want.lower()
    same = [i for i in items if low and low in (i.name.lower(), i.title.lower(), stem(i.name).lower(), i.path.lower())]
    if len(same) == 1:
        return same[0], []
    if same:
        return None, same[:8]
    found = match(items, want)
    if not found or found[0].cover < 0.34:
        return None, [m.item for m in found[:5]]
    close = [m for m in found if m.cover >= found[0].cover * 0.95 and m.explicit == found[0].explicit]
    return (found[0].item, []) if len(close) == 1 else (None, [m.item for m in close[:8]])


def line(it: Item, when) -> str:
    num = f" #{it.id}" if it.id is not None else ""
    size = f", {it.parts} part{'s' if it.parts != 1 else ''}" if it.parts else ""
    read = f", read {when(it.read_at).removeprefix('since ')}" if it.parts and it.read_at else ""
    title = f' titled "{it.title}"' if it.title not in ("", it.name, stem(it.name)) else ""
    return f"- {it.name}{num}{title} in {it.where}{size}{read}" + (f". NOTE: {it.note}" if it.note else "")


def overview(items: list[Item], when) -> str:
    folders = Counter(i.where for i in items if i.usable)
    out = [f"{sum(i.usable for i in items)} file(s) read, in {len(folders)} folder(s): "
           + ", ".join(f"{w} ({n})" for w, n in folders.most_common(25))]
    if len(folders) > 25:
        out[0] += f" and {len(folders) - 25} more folders"
    out += ["Read most recently:"] + [line(i, when) for i in [x for x in items if x.usable][:12]]
    off = [i for i in items if not i.usable]
    if off:
        out += [f"Known but not usable ({len(off)}):"] + [line(i, when) for i in off[:12]]
    return "\n".join(out)


def listing(items: list[Item], name: str, folder: str, when) -> str:
    if folder:
        items = [i for i in items if folder.lower() in i.where.lower()]
    if name:
        low = name.lower()
        found = [m.item for m in match(items, name) if m.cover >= 0.2]
        found = [i for i in items if (low in i.name.lower() or low in i.title.lower()) and i not in found] + found
    elif folder:
        found = items
    else:
        return overview(items, when)
    if not found:
        what = " ".join(x for x in (f"named like '{name}'" if name else "", f"in '{folder}'" if folder else "") if x)
        return (f"No file {what} among the {len(items)} looked at. It may have another name: try "
                "search_team_docs with what it is about, or ask your colleague where it is kept.")
    more = f"\n(+{len(found) - LIST_MAX} more: narrow the name or folder)" if len(found) > LIST_MAX else ""
    return f"{len(found)} file(s):\n" + "\n".join(line(i, when) for i in found[:LIST_MAX]) + more


# --------------------------------------------------------------- reading --- #
@dataclass
class Reading:
    head: str  # outline and what is shown, for the model
    chunks: list[DocChunk] = field(default_factory=list)


def _heading(meta: dict[str, Any]) -> str:
    for k in ("heading", "page", "slide", "sheet", "table"):
        if meta.get(k):
            return str(meta[k]) if k in ("heading", "page") else f"{k} {meta[k]}"
    return ""


def _outline(chunks: list[DocChunk]) -> str:
    out: list[str] = []
    last, used = "", 0
    for c in chunks:
        h = _heading(c.meta or {})[:90]
        if not h or h == last:
            continue
        last, row = h, f"{c.ordinal + 1}: {h}"
        if used + len(row) > OUTLINE_CHARS:
            out.append("…")
            break
        out.append(row)
        used += len(row) + 2
    return "; ".join(out)


def _take(order: Iterable[DocChunk], budget: int) -> list[DocChunk]:
    out, used = [], 0
    for c in order:
        if out and used + len(c.text) > budget:
            break
        out.append(c)
        used += len(c.text)
    return sorted(out, key=lambda c: c.ordinal)


def _best(chunks: list[DocChunk], question: str, qv: list[float] | None, skip: set[str]) -> list[DocChunk]:
    """Passages closest to the question first; the opening part breaks ties, because it says what the file is."""
    terms = {t for t in tokens(question) if t not in _STOP and t not in skip and len(t) > 1}
    texts = [set(tokens(f"{_heading(c.meta or {})} {c.text}")) for c in chunks]
    df = {t: sum(1 for ws in texts if _forms(t) & ws) for t in terms}

    def score(i: int) -> float:
        s = sum(math.log(1 + len(chunks) / df[t]) for t in terms if df[t] and _forms(t) & texts[i])
        if qv is not None and chunks[i].embedding is not None:
            s += 2 * sum(a * float(b) for a, b in zip(qv, chunks[i].embedding, strict=False))
        return s
    order = sorted(range(len(chunks)), key=lambda i: (-round(score(i), 3), i))
    return [chunks[i] for i in order]


async def read(session: AsyncSession, it: Item, find: str = "", part: int = 0, question: str = "",
               budget: int = READ_CHARS) -> Reading:
    """Passages of one file: those that contain `find`, those closest to `question`, or in order from `part`."""
    head = f"{it.label} in {it.where}, {it.parts} part(s)." + (f" NOTE: {it.note}." if it.note else "")
    if not it.usable:
        return Reading(f"You know this file but have none of its content: {it.note}.\n{it.label} in {it.where}")
    chunks = list((await session.exec(select(DocChunk).where(DocChunk.document_id == it.id)
                                      .order_by(DocChunk.ordinal))).all())  # type: ignore[arg-type]
    if outline := _outline(chunks):
        head += f"\nOutline (part: heading): {outline}"
    if find:
        want = [w.strip().lower() for w in find.split("|") if w.strip()]
        hits = [c for c in chunks if any(w in f"{_heading(c.meta or {})}\n{c.text}".lower() for w in want)]
        if part > 1:
            hits = [c for c in hits if c.ordinal >= part - 1]
        if not hits:
            return Reading(f"{head}\nNo part contains '{find}'. Try other words, or read it by part.")
        shown = _take(hits, budget)
        head += f"\n{len(hits)} part(s) contain '{find}'"
        left = hits[len(shown):]
    elif question:
        from app.ingestion.embedder import get_embedder

        qv = None
        if len(chunks) <= COSINE_MAX:
            qv = (await asyncio.to_thread(get_embedder().embed, [question]))[0]
        skip = {t for n in _names(it) for t in n}
        shown = _take(await asyncio.to_thread(_best, chunks, question, qv, skip), budget)
        left = []
    else:
        rest = chunks[max(0, min(part or 1, len(chunks)) - 1):]
        shown = _take(rest, budget)
        left = rest[len(shown):]
    head += f"\nShown: part {', '.join(str(c.ordinal + 1) for c in shown)} of {len(chunks)}"
    if left:
        head += f" (more: part={left[0].ordinal + 1})"
    elif len(shown) < len(chunks):
        head += " (the rest: read_team_file with find or part)"
    return Reading(head, shown)
