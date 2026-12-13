"""Teach The Watcher on-prem data: check the import folder, index it now, and see what a question finds.

    python -m app.ingest --check            # what would be imported: folders and their scope, file types, glossary
                                            # problems. Reads only; indexes nothing.
    python -m app.ingest                    # index now: the same sync the scheduled job runs (share, knowledge pack
                                            # and import folder together; a file missing from all three is removed)
    python -m app.ingest --find "QUESTION"  # the top passages for a question, with their scope and why they matched

Run it on the server: `docker compose exec backend python -m app.ingest --check`. The output names local folders
and files, so it stays on-prem like the data itself.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from pathlib import Path

from app.config import get_settings


def check() -> int:
    from app.ingestion import glossary
    from app.ingestion.onprem import SCOPE_FILE, ImportSource, _read_scope

    root = Path(get_settings().import_dir)
    if not root.is_dir():
        print(f"import folder {root} does not exist (mount ./imports, see docs/ONPREM-DATA.md)")
        return 1
    src = ImportSource(root)
    files = list(src.walk())
    problems = 0
    print(f"import folder {root}: {len(files)} files to index")
    by_folder: dict[str, Counter] = {}
    for f in files:
        rel = Path(f.path).relative_to(root)
        key = str(rel.parent) if rel.parent != Path(".") else "."
        by_folder.setdefault(key, Counter())[Path(f.path).suffix.lower() or "(none)"] += 1
    for folder, kinds in sorted(by_folder.items()):
        scope = src.scope(str(root / folder / "x"))
        label = "; ".join(f"{k}: {v}" for k, v in scope.items()) or "no scope"
        print(f"  {folder}/  {sum(kinds.values())} files ({', '.join(f'{n} {e}' for e, n in kinds.most_common())})"
              f"  [{label}]")
    for sf in sorted(root.rglob(SCOPE_FILE)):
        _, err = _read_scope(str(sf), sf.stat().st_mtime)
        if err:
            problems += 1
            print(f"  PROBLEM {sf.relative_to(root)}: {err}")
    skipped = [p for p in root.rglob("*") if p.is_file() and not p.name.startswith(".")
               and p.name != SCOPE_FILE and str(p) not in {f.path for f in files}]
    if skipped:
        exts = Counter(p.suffix.lower() or "(none)" for p in skipped)
        print(f"  skipped {len(skipped)} files (unsupported type or too big): "
              + ", ".join(f"{n} {e}" for e, n in exts.most_common(8)))
    g = glossary.load()
    kinds = Counter(t.kind for t in g.terms)
    print(f"glossary: {len(g.terms)} terms ({', '.join(f'{n} {k}' for k, n in kinds.most_common()) or 'none'}),"
          f" from {len(glossary.files())} file(s)")
    for e in g.errors:
        problems += 1
        print(f"  PROBLEM {e}")
    no_meaning = [t.name for t in g.terms if not t.meaning]
    if no_meaning:
        print(f"  {len(no_meaning)} terms have no meaning yet (they still rank as exact names)")
    print("OK" if not problems else f"{problems} problem(s)")
    return 0 if not problems else 1


async def index() -> int:
    from app.db import init_db, session_scope
    from app.ingestion.smb_watcher import index_once

    await init_db()
    async with session_scope() as s:
        st = await index_once(s)
    print(f"scanned {st.scanned}: {st.indexed} new or changed indexed, {st.unchanged} unchanged, "
          f"{st.removed} removed, {st.failed} failed")
    return 0 if not st.failed else 1


async def find(question: str, k: int) -> int:
    from app.db import init_db, session_scope
    from app.ingestion import glossary
    from app.ingestion.embedder import search
    from app.ingestion.onprem import SCOPE_KEYS

    await init_db()
    named = glossary.get().find(question)
    if named:
        print("site names in the question: " + "; ".join(t.line() for t in named))
    async with session_scope() as s:
        hits = await search(s, question, k=k)
    for i, h in enumerate(hits, 1):
        scope = "; ".join(f"{key}: {h.meta[key]}" for key in SCOPE_KEYS if h.meta.get(key))
        where = ", ".join(f"{key} {h.meta[key]}" for key in ("sheet", "rows", "lines", "key", "heading", "page")
                          if h.meta.get(key))
        print(f"{i}. [{h.via}] {h.title}  ({h.path}{', ' + where if where else ''})"
              + (f"\n   scope: {scope}" if scope else ""))
    return 0 if hits else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="check the import folder and glossary; index nothing")
    ap.add_argument("--find", metavar="QUESTION", help="show what search finds for a question")
    ap.add_argument("-k", type=int, default=6, help="passages to show with --find")
    a = ap.parse_args(argv)
    if a.check:
        return check()
    if a.find:
        return asyncio.run(find(a.find, a.k))
    return asyncio.run(index())


if __name__ == "__main__":
    sys.exit(main())
