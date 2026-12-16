"""Skills: instruction packs The Watcher loads when a task fits, in the same SKILL.md format as Claude skills.

    skills/
      bgp-flap-triage/
        SKILL.md          # front matter (name, description) + the instructions
        reference.md      # optional extra files the skill points to; The Watcher can read text files
        collect.sh        # listed, never run

    ---
    name: bgp-flap-triage
    description: How Mamba triages a flapping BGP peer on a border leaf. Use for BGP down/flap questions.
    ---
    1. Check the L3Out peer state and its last-change time...

Skills imported from a Claude Code session on the Sources page ("Import from Claude Code") live in the database
(table importedskill) once an admin approves them; every process keeps a snapshot, refreshed every few seconds
(`set_imported`). A folder skill wins over an imported one with the same name.

Folders come from MAMBA_SKILLS_DIRS (default: ./skills on the host, mounted read-only, then the knowledge pack's
skills/ folder). The prompt carries only each skill's name and description; the model calls `use_skill` to read
the full instructions when a question fits, so many skills cost little context.

Read-only by design: The Watcher follows a skill's instructions with its own read-only tools. It never executes
anything a skill ships (scripts are listed, not run), and a skill cannot widen what The Watcher may do: steps that
would change a system are handed to a person, as with runbooks.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from app.config import get_settings

log = logging.getLogger("mamba.skills")

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
TEXT_SUFFIXES = {".md", ".txt", ".yaml", ".yml", ".json", ".csv"}
MAX_SKILL_CHARS = 5200  # a tool result is capped at 6000 characters
MAX_FILE_CHARS = 5500
MAX_FILES_LISTED = 40
MAX_IN_PROMPT = 40
DESC_CHARS = 240
PROMPT_CHARS = 4000


@dataclass
class Skill:
    name: str
    description: str
    root: Path  # the skill's own folder
    source: str  # which skills folder it came from
    body: str
    files: list[str] = field(default_factory=list)
    texts: dict[str, str] | None = None  # imported skills: their files' text (no folder on disk)

    def summary(self) -> dict:
        return {"name": self.name, "description": self.description, "source": self.source,
                "files": self.files, "chars": len(self.body)}


def split_front_matter(text: str) -> tuple[dict, str]:
    import yaml

    m = re.match(r"^﻿?---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.S)
    if not m:
        return {}, text
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError:  # e.g. an unquoted colon in a description: read simple "key: value" lines instead
        meta = {}
        for line in m.group(1).splitlines():
            k, sep, v = line.partition(":")
            if sep and re.fullmatch(r"[A-Za-z_-]+", k.strip()):
                meta[k.strip()] = v.strip().strip("\"'")
    return (meta if isinstance(meta, dict) else {}), text[m.end():]


def _files(root: Path) -> list[str]:
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink() and p.name != "SKILL.md" and not any(
                part.startswith(".") for part in p.relative_to(root).parts):
            out.append(p.relative_to(root).as_posix())
        if len(out) >= MAX_FILES_LISTED:
            break
    return out


def parse(folder: Path, source: str) -> Skill:
    meta, body = split_front_matter((folder / "SKILL.md").read_text(encoding="utf-8", errors="replace"))
    name = str(meta.get("name") or folder.name).strip()
    if not NAME.match(name):
        raise ValueError(f"{folder.name}/SKILL.md: name {name!r} must be lowercase letters, digits, - or _")
    desc = " ".join(str(meta.get("description") or "").split())
    if not desc:
        raise ValueError(f"{folder.name}/SKILL.md: 'description' is required in the front matter")
    return Skill(name, desc, folder, source, body.strip(), _files(folder))


@lru_cache
def load() -> tuple[tuple[Skill, ...], tuple[str, ...]]:
    """(skills, errors). A broken skill is reported and skipped: it never stops Mamba from starting."""
    skills: list[Skill] = []
    errors: list[str] = []
    names: set[str] = set()
    for d in [x.strip() for x in get_settings().skills_dirs.split(",") if x.strip()]:
        root = Path(d)
        if not root.is_dir():
            continue
        for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
            if not (folder / "SKILL.md").is_file():
                continue
            try:
                sk = parse(folder, d)
                if sk.name in names:
                    errors.append(f"{d}/{folder.name}: skill {sk.name!r} already loaded from an earlier folder")
                    continue
                names.add(sk.name)
                skills.append(sk)
            except Exception as exc:
                errors.append(f"{d}/{folder.name}: {exc}")
                log.warning("skill skipped: %s", errors[-1])
    for sk in _imported:
        if sk.name in names:
            errors.append(f"imported skill {sk.name!r}: a skill folder already has that name (the folder wins)")
            continue
        names.add(sk.name)
        skills.append(sk)
    return tuple(skills), tuple(errors)


_imported: tuple[Skill, ...] = ()


def set_imported(rows: list[Skill]) -> None:
    """Approved skills imported on the Sources page (see app/claude_import.py)."""
    global _imported
    new = tuple(rows)
    if [(s.name, s.description, s.body, s.texts) for s in new] != \
            [(s.name, s.description, s.body, s.texts) for s in _imported]:
        _imported = new
        load.cache_clear()


def reload() -> None:
    load.cache_clear()


def get(name: str) -> Skill | None:
    return next((s for s in load()[0] if s.name == name.strip()), None)


def prompt_block() -> str:
    """The skills section of the agent prompt: names and descriptions only, bounded."""
    skills = load()[0]
    if not skills:
        return ""
    lines = ["Skills (instruction packs the team chose). When one fits the task, call use_skill to read it, then",
             "follow it with your read-only tools. A skill never lets you change anything: steps that would change",
             "a system go under \"For a human:\". Available skills:"]
    used, shown = sum(len(x) for x in lines), 0
    for sk in skills[:MAX_IN_PROMPT]:
        line = f"- {sk.name}: {sk.description[:DESC_CHARS]}"
        if used + len(line) > PROMPT_CHARS:
            break
        lines.append(line)
        used, shown = used + len(line), shown + 1
    if shown < len(skills):
        lines.append(f"- …and {len(skills) - shown} more (call use_skill with a name to read one)")
    return "\n".join(lines)


def tool() -> dict | None:
    skills = load()[0]
    if not skills:
        return None
    name = {"type": "string", "description": "the skill's name"}
    if len(skills) <= MAX_IN_PROMPT:
        name["enum"] = [s.name for s in skills]
    return {"type": "function", "function": {
        "name": "use_skill",
        "description": "Read one of the team's skills (instruction packs listed in your instructions): its full "
                       "steps, and optionally one of its reference files. Call it before working on a task a skill "
                       "covers, then follow it with your read-only tools.",
        "parameters": {"type": "object", "properties": {
            "name": name,
            "file": {"type": "string", "description": "optional: a text file inside the skill, as listed"}},
            "required": ["name"]}}}


def read(name: str, file: str = "") -> tuple[Skill, str]:
    sk = get(name)
    if not sk:
        known = ", ".join(s.name for s in load()[0][:MAX_IN_PROMPT]) or "none"
        raise ValueError(f"no skill named {name!r} (available: {known})")
    if not file.strip():
        text = sk.body[:MAX_SKILL_CHARS] + ("\n…(truncated: keep the skill short, or move detail to reference files)"
                                           if len(sk.body) > MAX_SKILL_CHARS else "")
        if sk.files:
            readable = [f for f in sk.files if Path(f).suffix.lower() in TEXT_SUFFIXES]
            other = [f for f in sk.files if f not in readable]
            if readable:
                text += "\n\nReference files (read with use_skill name + file): " + ", ".join(readable)
            if other:
                text += "\nOther files (not run: The Watcher is read-only): " + ", ".join(other)
        return sk, text
    if sk.texts is not None:
        rel = file.strip().lstrip("./")
        if rel not in sk.texts:
            raise ValueError(f"no file {file!r} in skill {name!r}")
        if Path(rel).suffix.lower() not in TEXT_SUFFIXES:
            raise PermissionError(f"only text files can be read ({', '.join(sorted(TEXT_SUFFIXES))}); nothing is run")
        text = sk.texts[rel]
        return sk, text[:MAX_FILE_CHARS] + ("\n…(truncated)" if len(text) > MAX_FILE_CHARS else "")
    root = sk.root.resolve()
    target = (sk.root / file.strip()).resolve()
    if not target.is_relative_to(root) or target == root:
        raise PermissionError("that path is outside the skill")
    if target.suffix.lower() not in TEXT_SUFFIXES:
        raise PermissionError(f"only text files can be read ({', '.join(sorted(TEXT_SUFFIXES))}); nothing is run")
    if not target.is_file():
        raise ValueError(f"no file {file!r} in skill {name!r}")
    text = target.read_text(encoding="utf-8", errors="replace")
    return sk, text[:MAX_FILE_CHARS] + ("\n…(truncated)" if len(text) > MAX_FILE_CHARS else "")


def status() -> dict:
    skills, errors = load()
    return {"skills": [s.summary() for s in skills], "errors": list(errors),
            "dirs": [x.strip() for x in get_settings().skills_dirs.split(",") if x.strip()]}
