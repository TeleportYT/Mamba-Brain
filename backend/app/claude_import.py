"""Import from Claude Code: skills and memory that an internal Claude Code session built up about this environment.

Uploaded on the Sources page (a folder or files, read in the browser and sent as text; nothing is fetched):

* Skills: every `SKILL.md` (with its folder's text files) becomes a Mamba skill, waiting for an admin to approve
  it. Like any skill it is instructions only: scripts are kept as text and listed, never run, and The Watcher
  follows it with its read-only tools. Steps that would change a system are flagged in the preview.
* Memory: `MEMORY.md` and the memory files it links (any other .md outside a skill folder too) are split into
  single facts: one per bullet, or per paragraph. Each fact is staged as learned knowledge waiting for approval
  (source `claude-code`, confidence `observed`), so an admin approves or turns down each one.

Both are shown first as a preview, with secrets blanked (app.ingestion.redact) and anything the leak check still
finds flagged. Only what the person ticks is staged.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from app.ingestion.redact import redact

log = logging.getLogger("mamba.claude_import")

SOURCE = "claude-code"
MAX_FILES = 600
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
MAX_FACT_CHARS = 2000
SKILL_FILE = "SKILL.md"
INDEX_FILE = "MEMORY.md"
TEXT_EXT = {".md", ".txt", ".yaml", ".yml", ".json", ".csv", ".sh", ".py", ".ps1", ".cfg", ".conf", ".ini", ".toml",
            ".j2", ".xml", ".sql"}
# Steps a skill might carry that would change a system: shown as warnings (The Watcher hands them to a person)
WRITE_HINTS = [
    (re.compile(r"(?i)\bcurl\b[^\n]*\s-X\s*(?:POST|PUT|PATCH|DELETE)\b"),
     "an HTTP write (curl -X POST/PUT/PATCH/DELETE)"),
    (re.compile(r"(?i)\b(?:requests|httpx)\.(?:post|put|patch|delete)\("), "an HTTP write in code"),
    (re.compile(r"(?im)^\s*(?:conf(?:igure)?\s+t(?:erminal)?|config\s+t)\b"), "device configuration mode"),
    (re.compile(r"(?i)\b(?:kubectl|helm)\s+(?:apply|delete|patch|scale|rollout|install|upgrade)\b"),
     "a Kubernetes change"),
    (re.compile(r"(?i)\b(?:rm\s+-rf?|del\s+/[fsq]|format\s+[a-z]:)"), "deleting files"),
    (re.compile(r"(?i)\b(?:reload|reboot|shutdown|write\s+mem(?:ory)?|copy\s+run(?:ning-config)?\s+start)"),
     "a reload, reboot or saving device config"),
    (re.compile(r"(?i)\bansible-playbook\b|\bterraform\s+(?:apply|destroy)\b"),
     "an automation run that changes systems"),
]


@dataclass
class UploadFile:
    path: str
    content: str


@dataclass
class SkillPreview:
    name: str
    description: str
    folder: str
    body: str
    files: dict[str, str]
    warnings: list[str] = field(default_factory=list)
    secrets_blanked: int = 0
    error: str = ""
    exists: str = ""  # "folder" | "imported" | "" : a skill with this name already exists
    sha256: str = ""

    def view(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "folder": self.folder,
                "files": sorted(self.files), "warnings": self.warnings, "secrets_blanked": self.secrets_blanked,
                "error": self.error, "exists": self.exists, "chars": len(self.body), "preview": self.body[:1500]}


@dataclass
class FactPreview:
    idx: int
    text: str
    file: str
    heading: str
    kind: str
    secrets_blanked: int = 0
    leak: list[str] = field(default_factory=list)
    duplicate: bool = False

    def view(self) -> dict[str, Any]:
        return {"idx": self.idx, "text": self.text, "file": self.file, "heading": self.heading, "kind": self.kind,
                "secrets_blanked": self.secrets_blanked, "leak": self.leak, "duplicate": self.duplicate}


# ------------------------------------------------------------------ input -- #
def clean_files(raw: list[dict[str, Any]]) -> tuple[list[UploadFile], list[str]]:
    """Normalise paths, drop what is not text or too big. Returns (files, skipped-notes)."""
    out: list[UploadFile] = []
    skipped: list[str] = []
    total = 0
    if len(raw) > MAX_FILES:
        raise ValueError(f"at most {MAX_FILES} files at once")
    for f in raw:
        path = str(f.get("path") or "").replace("\\", "/").strip("/")
        parts = [p for p in path.split("/") if p and p != "."]
        if not parts or ".." in parts:
            skipped.append(f"{path or '?'}: bad path")
            continue
        if any(p.startswith(".") and p not in (".claude",) for p in parts):
            continue  # hidden files and folders (.git, .DS_Store)
        content = f.get("content")
        if not isinstance(content, str):
            skipped.append(f"{path}: not text")
            continue
        size = len(content.encode("utf-8", errors="replace"))
        if size > MAX_FILE_BYTES:
            skipped.append(f"{path}: over {MAX_FILE_BYTES // 1024} KB")
            continue
        if PurePosixPath(path).suffix.lower() not in TEXT_EXT and PurePosixPath(path).name != SKILL_FILE:
            skipped.append(f"{path}: file type not imported")
            continue
        total += size
        if total > MAX_TOTAL_BYTES:
            raise ValueError(f"the upload is over {MAX_TOTAL_BYTES // (1024 * 1024)} MB: "
                             "import skills and memory separately")
        out.append(UploadFile("/".join(parts), content.replace("\r\n", "\n")))
    return out, skipped


def _blank(text: str) -> tuple[str, int]:
    after = redact(text, data=True)
    return after, after.count("<redacted>") - text.count("<redacted>")


def _leaks(text: str) -> list[str]:
    from app.leakcheck import scan_text

    return sorted({h.rule.replace("secret: ", "") for h in scan_text(text, [], "<import>")})


# ----------------------------------------------------------------- skills -- #
def find_skills(files: list[UploadFile], existing: dict[str, str]) -> tuple[list[SkillPreview], set[str]]:
    """Every SKILL.md and the text files under its folder. Returns (skills, paths used by skills)."""
    from app import skills as sk_mod

    roots = sorted({str(PurePosixPath(f.path).parent) for f in files if PurePosixPath(f.path).name == SKILL_FILE},
                   key=len, reverse=True)
    used: set[str] = set()
    out: list[SkillPreview] = []
    for root in roots:
        prefix = "" if root == "." else root + "/"
        mine = [f for f in files if f.path not in used and (f.path.startswith(prefix) or not prefix)]
        skill_md = next(f for f in mine if f.path == f"{prefix}{SKILL_FILE}")
        used.update(f.path for f in mine)
        meta, body = sk_mod.split_front_matter(skill_md.content)
        folder = PurePosixPath(root).name if root != "." else "skill"
        name = str(meta.get("name") or folder).strip()
        desc = " ".join(str(meta.get("description") or "").split())
        body, n = _blank(body.strip())
        texts: dict[str, str] = {}
        for f in mine:
            if f.path == skill_md.path:
                continue
            t, k = _blank(f.content)
            texts[f.path[len(prefix):]] = t
            n += k
        p = SkillPreview(name=name, description=desc, folder=root, body=body, files=texts, secrets_blanked=n)
        if not sk_mod.NAME.match(name):
            p.error = f"name {name!r} must be lowercase letters, digits, - or _ (set `name:` in SKILL.md)"
        elif not desc:
            p.error = "SKILL.md needs a `description:` in its front matter (it tells The Watcher when to use it)"
        p.exists = existing.get(name, "")
        for rx, what in WRITE_HINTS:
            for text in [body, *texts.values()]:
                if rx.search(text):
                    p.warnings.append(f"contains {what}: The Watcher will hand such steps to a person, never run them")
                    break
        leaks = _leaks("\n".join([body, *texts.values()]))
        if leaks:
            p.warnings.append("still looks like it holds a secret after blanking (" + ", ".join(leaks)
                              + "): check it before approving")
        p.sha256 = hashlib.sha256((name + desc + body + "".join(f"{k}\0{v}" for k, v in sorted(texts.items())))
                                  .encode()).hexdigest()
        out.append(p)
    return sorted(out, key=lambda x: x.name), used


# ----------------------------------------------------------------- memory -- #
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+\.md)\)")
_BULLET = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_PROC = re.compile(r"(?i)^(?:to |how to |steps?:|run |use |check |first |then )|\b(?:step \d|→|->)")
_PREF = re.compile(r"(?i)\b(?:prefer|prefers|preference|always|never|don't|do not|must not|should not|wants?)\b")
_LESSON = re.compile(r"(?i)\b(?:root cause|lesson|postmortem|learned|turned out|was caused by|gotcha|pitfall)\b")


def _kind(text: str) -> str:
    if _LESSON.search(text):
        return "lesson"
    if _PREF.search(text):
        return "preference"
    if _PROC.search(text) or text.count("\n- ") >= 2:
        return "procedure"
    return "fact"


def split_facts(text: str) -> list[tuple[str, str]]:
    """(heading path, fact) for each top-level bullet (with its sub-bullets and continuation lines) or paragraph.
    Front matter, link-only index lines and empty lines are dropped."""
    from app.skills import split_front_matter

    meta, body = split_front_matter(text)
    title = str(meta.get("name") or meta.get("title") or "").strip()
    out: list[tuple[str, str]] = []
    heads: list[tuple[int, str]] = []
    cur: list[str] = []
    in_fence = False

    def flush() -> None:
        t = "\n".join(cur).strip()
        cur.clear()
        if not t:
            return
        only_links = _LINK.sub("", t).strip(" -*:\n")
        first = _LINK.match(t.lstrip(" -*"))
        if (_LINK.search(t) and len(only_links) < 25) or (
            first and "\n" not in t and "://" not in first.group(2)
        ):
            return  # an index line pointing at another memory file
        path = " > ".join([*([title] if title else []), *[h for _, h in heads]])
        out.append((path, t))

    for line in body.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            cur.append(line)
            continue
        if in_fence:
            cur.append(line)
            continue
        h = _HEADING.match(line)
        if h:
            flush()
            level = len(h.group(1))
            while heads and heads[-1][0] >= level:
                heads.pop()
            heads.append((level, h.group(2).strip()))
            continue
        b = _BULLET.match(line)
        if b and len(b.group(1).replace("\t", "    ")) < 2:  # a top-level bullet starts a new fact
            flush()
            cur.append(b.group(2))
            continue
        if not line.strip():
            flush()
            continue
        cur.append(line.rstrip())
    flush()
    return out


def find_facts(files: list[UploadFile], used: set[str], pending: set[str]) -> list[FactPreview]:
    """MEMORY.md first, then the files it links (in its order), then any other loose .md file."""
    mem = [f for f in files if f.path not in used and f.path.endswith(".md")]
    by_name = {PurePosixPath(f.path).name: f for f in mem}
    order: list[UploadFile] = []
    for idx in [f for f in mem if PurePosixPath(f.path).name == INDEX_FILE]:
        order.append(idx)
        for _, target in _LINK.findall(idx.content):
            t = by_name.get(PurePosixPath(target).name)
            if t and t not in order:
                order.append(t)
    order += [f for f in mem if f not in order]
    facts: list[FactPreview] = []
    seen: set[str] = set()
    for f in order:
        for head, text in split_facts(f.content):
            text = text[:MAX_FACT_CHARS]
            clean, n = _blank(text)
            key = " ".join(clean.split()).casefold()
            if len(clean.strip()) < 20 or key in seen:
                continue
            seen.add(key)
            body = f"{head}: {clean}" if head and head.casefold() not in clean[:len(head) + 5].casefold() else clean
            facts.append(FactPreview(idx=len(facts), text=body, file=f.path, heading=head, kind=_kind(clean),
                                     secrets_blanked=n, leak=_leaks(clean), duplicate=body[:8000] in pending))
    return facts


# ----------------------------------------------------------------- preview -- #
async def existing_skill_names(session) -> dict[str, str]:
    from sqlmodel import select

    from app import skills
    from app.models import ImportedSkill

    out = {s.name: "folder" for s in skills.load()[0] if s.texts is None}
    for r in (await session.exec(select(ImportedSkill).where(ImportedSkill.status == "approved"))).all():
        out.setdefault(r.name, "imported")
    return out


async def pending_contents(session) -> set[str]:
    from sqlmodel import select

    from app.models import MemoryProposal, ProposalStatus

    rows = (await session.exec(select(MemoryProposal.content).where(
        MemoryProposal.status.in_([ProposalStatus.pending, ProposalStatus.approved])))).all()  # type: ignore
    return set(rows)


async def preview(session, raw: list[dict[str, Any]]) -> dict[str, Any]:
    files, skipped = clean_files(raw)
    skills, used = find_skills(files, await existing_skill_names(session))
    facts = find_facts(files, used, await pending_contents(session))
    return {"skills": [s.view() for s in skills], "facts": [f.view() for f in facts], "skipped": skipped,
            "files": len(files), "_skills": skills, "_facts": facts}


# ------------------------------------------------------------ approved -- #
def skill_from_row(r):
    from pathlib import Path

    from app.skills import Skill

    return Skill(r.name, r.description, Path(f"/imported-skills/{r.name}"), "imported from Claude Code", r.body,
                 sorted(r.files)[:40], texts=dict(r.files))


async def refresh_skills(session=None) -> None:
    from sqlmodel import select

    from app import skills
    from app.db import session_scope
    from app.models import ImportedSkill

    async def run(s):
        rows = (await s.exec(select(ImportedSkill).where(ImportedSkill.status == "approved")
                             .order_by(ImportedSkill.name))).all()  # type: ignore[arg-type]
        skills.set_imported([skill_from_row(r) for r in rows])

    if session is not None:
        await run(session)
    else:
        async with session_scope() as s:
            await run(s)
