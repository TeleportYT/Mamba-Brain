"""The site glossary: what this environment's own names mean.

Environment, network, application, tenant and site names carry meaning (ORION is the payments tenant, PROD-A is
production in the first DC) that no embedding model can know, and they often have no digit in them, so plain
keyword ranking treats them as ordinary words. The glossary fixes both:

* a question that names a term (or one of its aliases) treats it like an exact identifier: chunks that hold it
  (in their text or in the scope of their folder) lead the results;
* the term's meaning is added to the semantic query, so "the payments tenant" also finds ORION's documents;
* chunks scoped to a term embed its meaning too (see embedder.upsert_document);
* on-prem, every name is added to the leakcheck denylist (app.leakcheck), so a report that leaves the site can't
  carry one.

The team's network map (Networks page) adds the sites, networks and VRFs a person confirmed there.

Files: every `glossary.yaml` / `glossary.yml` / `glossary.csv` in the import folder (MAMBA_IMPORT_DIR, any depth,
so each team can keep its own), plus MAMBA_GLOSSARY_FILE if set. They hold REAL names: they live on-prem only.

    terms:
      - name: ORION
        kind: tenant              # tenant | environment | network | application | site | other
        meaning: Payments platform tenant, card processing, PCI scope
        aliases: [ORN, orion-prod]
        public: false             # true = a generic word (e.g. "core"), not added to the leak denylist

CSV columns: name, kind, meaning, aliases (separated by `;`), public.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.config import get_settings

log = logging.getLogger("mamba.glossary")
NAMES = ("glossary.yaml", "glossary.yml", "glossary.csv")
KINDS = ("tenant", "environment", "network", "application", "site", "other")
TTL_S = 60.0


@dataclass
class Term:
    name: str
    kind: str = "other"
    meaning: str = ""
    aliases: list[str] = field(default_factory=list)
    public: bool = False
    source: str = ""

    @property
    def variants(self) -> list[str]:
        return [self.name, *self.aliases]

    def line(self) -> str:
        al = f" (also {', '.join(self.aliases)})" if self.aliases else ""
        return f"{self.name}{al}: {self.kind}" + (f", {self.meaning}" if self.meaning else "")


def _rx(variant: str) -> re.Pattern[str]:
    # whole token, any case: ORION matches "orion," but not "ORIONX" or "orion-prod" (list that as an alias)
    return re.compile(rf"(?<![\w-]){re.escape(variant)}(?![\w-])", re.I)


@dataclass
class Glossary:
    terms: list[Term] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._rx = [(t, [_rx(v) for v in t.variants if v.strip()]) for t in self.terms]
        self._by = {v.lower(): t for t in self.terms for v in t.variants}

    def find(self, text: str) -> list[Term]:
        """Terms that the text names (by name or alias), in glossary order."""
        return [t for t, rxs in self._rx if any(r.search(text) for r in rxs)]

    def get(self, name: str) -> Term | None:
        return self._by.get(str(name).strip().lower())

    def meaning_of(self, value: str) -> str:
        t = self.get(value)
        return t.meaning if t else ""


def _term(d: dict, source: str) -> Term | None:
    name = str(d.get("name") or "").strip()
    if not name:
        return None
    al = d.get("aliases") or []
    if isinstance(al, str):
        al = [a for a in re.split(r"[;,]", al)]
    kind = str(d.get("kind") or "other").strip().lower()
    pub = d.get("public", False)
    pub = pub if isinstance(pub, bool) else str(pub).strip().lower() in ("1", "true", "yes", "y")
    return Term(name, kind if kind in KINDS else "other", str(d.get("meaning") or "").strip(),
                [a.strip() for a in map(str, al) if a.strip() and a.strip().lower() != name.lower()], pub, source)


def parse_file(name: str, data: bytes) -> tuple[list[Term], list[str]]:
    """Terms in one glossary file, and what was wrong with it (by line/entry number, never the content)."""
    from app.ingestion.parsers import decode_text

    text = decode_text(data)
    rows: list[dict] = []
    errors: list[str] = []
    if name.lower().endswith(".csv"):
        rows = [{(k or "").strip().lower(): v for k, v in r.items()} for r in csv.DictReader(io.StringIO(text))]
    else:
        import yaml

        try:
            doc = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:
            return [], [f"{name}: not valid YAML ({getattr(exc, 'problem', 'parse error')})"]
        rows = doc.get("terms", []) if isinstance(doc, dict) else doc if isinstance(doc, list) else []
        if isinstance(doc, dict) and not rows:  # short form: NAME: meaning
            rows = [{"name": k, "meaning": v} for k, v in doc.items() if isinstance(v, str)]
    terms = []
    for i, r in enumerate(rows, 1):
        t = _term(r, name) if isinstance(r, dict) else None
        if t is None:
            errors.append(f"{name}: entry {i} has no name")
        else:
            terms.append(t)
    return terms, errors


def files() -> list[Path]:
    s = get_settings()
    out: list[Path] = []
    root = Path(s.import_dir)
    try:
        if root.is_dir():
            out += sorted(p for p in root.rglob("*") if p.name.lower() in NAMES and p.is_file()
                          and not any(part.startswith(".") for part in p.relative_to(root).parts))
    except OSError as exc:
        log.warning("glossary scan failed: %s", exc)
    if s.glossary_file and Path(s.glossary_file).is_file():
        out.append(Path(s.glossary_file))
    return out


_team: list[Term] = []  # names the team confirmed on the network map (app/engine/topology.py)


def set_team_terms(terms: list[Term]) -> None:
    global _team, _cache
    if terms != _team:
        _team, _cache = terms, None


def load(paths: list[Path] | None = None) -> Glossary:
    terms: list[Term] = []
    errors: list[str] = []
    seen: dict[str, Term] = {}
    for p in files() if paths is None else paths:
        try:
            ts, errs = parse_file(p.name, p.read_bytes())
        except OSError as exc:
            errors.append(f"{p.name}: unreadable ({exc.strerror})")
            continue
        errors += errs
        for t in ts:
            if t.name.lower() in seen:  # the same name in two teams' files: merge aliases, keep the first meaning
                first = seen[t.name.lower()]
                first.aliases += [a for a in t.aliases if a not in first.aliases]
                first.meaning = first.meaning or t.meaning
                continue
            seen[t.name.lower()] = t
            terms.append(t)
    # then the network map; a name the glossary files already explain keeps their meaning
    terms += [t for t in (_team if paths is None else []) if t.name.lower() not in seen]
    return Glossary(terms, errors)


_cache: tuple[float, tuple, Glossary] | None = None


def get() -> Glossary:
    """The current glossary, re-read when a file changes (checked at most once a minute)."""
    global _cache
    now = time.monotonic()
    if _cache and now - _cache[0] < TTL_S:
        return _cache[2]
    fs = files()
    sig = tuple((str(p), p.stat().st_mtime) for p in fs if p.exists())
    if _cache and _cache[1] == sig:
        _cache = (now, sig, _cache[2])
        return _cache[2]
    g = load()
    for e in g.errors:
        log.warning("glossary: %s", e)
    _cache = (now, sig, g)
    return g


def reset() -> None:
    global _cache
    _cache = None


def mtime() -> float:
    """Newest glossary file time: a changed meaning re-embeds the chunks scoped to that name."""
    get()
    return max((m for _, m in _cache[1]), default=0.0) if _cache else 0.0
