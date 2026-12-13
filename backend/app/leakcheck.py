"""Leak check: nothing real from on-prem in what leaves it, and no secrets in the repo.

    python -m app.leakcheck                       # every file git tracks in this repo
    python -m app.leakcheck path ...              # just these files (the pre-commit hook passes staged files)
    MAMBA_DENYLIST_FILE=~/mamba-denylist.txt python -m app.leakcheck

Two kinds of check:

* Secrets (always on): private keys, GitHub/NVIDIA/AWS tokens, JWTs, `password=` with a value.
* Denylist (optional): a file of regexes, one per line (`#` comments), with the REAL names that must never
  appear off-site: site and fabric names, APIC/Avi hostnames, tenant and customer names, internal domains,
  real subnets. It lives only on your PC or on-prem, never in git (a CI secret can hold a copy).
  On-prem, every name in the site glossary (app.ingestion.glossary) is added to it automatically.

Hits are reported as file:line and the entry NUMBER only, never the matched text, so the report itself
can't leak. Office files (docx, pptx, vsdx) and PDFs are checked through the same parsers as indexing.
A line ending in `leakcheck: allow` is skipped (for test fixtures that must look like a secret).

On-prem, `python -m app.contract` runs the same check on its own report before printing it.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

SECRETS: list[tuple[str, re.Pattern[str]]] = [
    ("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{40,}")),
    ("NVIDIA API key", re.compile(r"\bnvapi-[A-Za-z0-9_-]{30,}")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("password value", re.compile(r"(?i)\b(?:password|passwd|secret_id|api_key|token)\s*[=:]\s*(['\"])"
                                  r"(?![^\s'\"]*(?:REPLACE|CHANGE))(?!<|\$\{)[^\s'\"]{8,}\1")),
    ("password in env file", re.compile(r"^\s*[A-Z0-9_]*(?:PASSWORD|SECRET|API_KEY|TOKEN)="
                                        r"(?![^\s#]*(?:REPLACE|CHANGE))(?!<|\$)[^\s#]{8,}")),
]
ALLOW = "leakcheck: allow"
OFFICE = {".docx", ".pptx", ".vsdx", ".pdf"}
SKIP_SUFFIX = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".ttf", ".gz", ".zip", ".lock"}
SKIP_NAMES = {"package-lock.json"}


@dataclass
class Hit:
    path: str
    line: int
    rule: str  # "secret: <kind>" or "denylist #<n>"

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}"


def glossary_denylist() -> list[re.Pattern[str]]:
    """Every name and alias in the site glossary (on-prem, in the import folder): real names by definition, so they
    are on the denylist without anyone copying them there. Terms marked `public: true` (generic words) are not."""
    try:
        from app.ingestion import glossary

        terms = glossary.load().terms
    except Exception:  # no settings / no import folder (a dev PC): nothing to add
        return []
    return [re.compile(rf"(?<![\w-]){re.escape(v)}(?![\w-])", re.IGNORECASE)
            for t in terms if not t.public for v in t.variants if len(v.strip()) >= 2]


def load_denylist(path: str | None = None, glossary: bool = True) -> list[re.Pattern[str]]:
    """Regexes from the denylist file (MAMBA_DENYLIST_FILE), then the site glossary's names (entries after the
    file's are glossary names, in glossary order). Missing file and no glossary = no denylist."""
    path = path or os.environ.get("MAMBA_DENYLIST_FILE", "")
    extra = glossary_denylist() if glossary else []
    if not path or not Path(path).expanduser().is_file():
        return extra
    out = []
    for n, raw in enumerate(Path(path).expanduser().read_text(encoding="utf-8").splitlines(), 1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        try:
            out.append(re.compile(s, re.IGNORECASE))
        except re.error as exc:
            raise ValueError(f"denylist line {n} is not a valid regex: {exc}") from exc
    return out + extra


def scan_text(text: str, deny: list[re.Pattern[str]], path: str = "<text>", secrets: bool = True) -> list[Hit]:
    hits = []
    for i, line in enumerate(text.splitlines(), 1):
        if line.rstrip().endswith(ALLOW):
            continue
        if secrets:
            hits += [Hit(path, i, f"secret: {kind}") for kind, rx in SECRETS if rx.search(line)]
        hits += [Hit(path, i, f"denylist #{n}") for n, rx in enumerate(deny, 1) if rx.search(line)]
    return hits


def file_text(p: Path) -> str | None:
    if p.name in SKIP_NAMES or p.suffix.lower() in SKIP_SUFFIX or not p.is_file():
        return None
    data = p.read_bytes()
    if p.suffix.lower() in OFFICE:
        from app.ingestion.parsers import parse

        try:
            return parse(p.name, data).full_text
        except Exception:  # unreadable office file: say so instead of passing it silently
            return "\x00unreadable"
    if b"\x00" in data[:4096]:
        return None  # other binary
    return data.decode("utf-8", errors="replace")


def scan_files(paths: list[Path], deny: list[re.Pattern[str]], root: Path | None = None) -> list[Hit]:
    hits = []
    for p in paths:
        text = file_text(p)
        if text is None:
            continue
        rel = str(p.relative_to(root)) if root and p.is_relative_to(root) else str(p)
        if text == "\x00unreadable":
            hits.append(Hit(rel, 0, "unreadable office file (check it by hand)"))
            continue
        hits += scan_text(text, deny, rel)
    return hits


def tracked_files(root: Path) -> list[Path]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [root / f for f in out.decode().split("\0") if f]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="*", help="files to check (default: every file git tracks)")
    ap.add_argument("--denylist", help="regex file (default: $MAMBA_DENYLIST_FILE)")
    ap.add_argument("--require-denylist", action="store_true", help="fail if no denylist is configured")
    a = ap.parse_args(argv)
    deny = load_denylist(a.denylist)
    if a.require_denylist and not deny:
        print("no denylist configured (MAMBA_DENYLIST_FILE)", file=sys.stderr)
        return 2
    root = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                               text=True).stdout.strip() or ".").resolve()
    files = [Path(p).resolve() for p in a.paths] if a.paths else tracked_files(root)
    hits = scan_files(files, deny, root)
    for h in hits:
        print(h)
    print(f"leakcheck: {len(files)} files, {len(deny)} denylist entries, {len(hits)} hits", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
