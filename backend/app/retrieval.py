"""Retrieval checks: golden queries that must keep finding the right document (no model needed).

    python -m app.retrieval                 # demo set against whatever is indexed now
    python -m app.retrieval --set pack      # the Mamba-Knowledge pack (indexed from MAMBA_KNOWLEDGE_PACK_DIR),
                                            # plus the pack's own tests/golden-queries.json if it has one
    python -m app.retrieval --index DIR     # index DIR (a pack or a docs folder) first, then check

Each query passes when a chunk of the expected document (a path substring, or a list of acceptable ones) is in
the top N hits. The output is
the query, the rank and the matching file name only, never document text, so it is safe to run on-prem.
Add a query whenever a page must stay findable; a search change that loses one fails CI.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from app.config import get_settings
from app.db import init_db, session_scope
from app.ingestion.embedder import search

SETS = Path(__file__).resolve().parent.parent / "evals"  # golden sets in evals/retrieval/


@dataclass
class Result:
    query: str
    expect: str
    rank: int  # 1-based; 0 = not found in the top N
    via: str = ""

    @property
    def ok(self) -> bool:
        return self.rank > 0


def load(name: str) -> dict:
    """A golden set. `pack` also takes the pack's own tests/golden-queries.json, when the pack ships one."""
    p = Path(name) if name.endswith(".json") else SETS / "retrieval" / f"{name}.json"
    spec = json.loads(p.read_text())
    own = Path(get_settings().knowledge_pack_dir) / "tests" / "golden-queries.json"
    if name == "pack" and own.is_file():
        extra = json.loads(own.read_text())
        spec = {**spec, "top": max(int(spec.get("top", 3)), int(extra.get("top", 3))),
                "queries": spec["queries"] + extra.get("queries", [])}
    return spec


async def run(spec: dict, session) -> list[Result]:
    top = int(spec.get("top", 3))
    out = []
    for q in spec["queries"]:
        q = {"q": q.get("q") or q["query"], "expect": q["expect"]}  # the pack's own file says "query"
        hits = await search(session, q["q"], k=top)
        want = q["expect"] if isinstance(q["expect"], list) else [q["expect"]]
        rank, via = next(((i + 1, h.via) for i, h in enumerate(hits) if any(w in h.path for w in want)), (0, ""))
        out.append(Result(q["q"], " | ".join(want), rank, via))
    return out


async def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--set", default="demo", help="demo | pack | path/to/set.json")
    ap.add_argument("--index", action="append", default=[], metavar="DIR",
                    help="index this folder first (repeatable); a folder with SHA256SUMS.txt is read as a pack")
    ap.add_argument("--min", type=int, default=None, metavar="N",
                    help="pass when at least N queries find their document (default: all of them)")
    ap.add_argument("--summary", metavar="FILE", help="append a one-line score to this Markdown file (CI summary)")
    a = ap.parse_args(argv)
    spec = load(a.set)
    await init_db()
    async with session_scope() as s:
        if a.index:
            from app.ingestion.smb_watcher import LocalSource, MultiSource, PackSource, index_once

            srcs = [PackSource(Path(d)) if (Path(d) / "SHA256SUMS.txt").exists() else LocalSource(Path(d))
                    for d in a.index]
            st = await index_once(s, MultiSource(srcs))
            print(f"indexed {st.indexed}, unchanged {st.unchanged}, failed {st.failed}")
        res = await run(spec, s)
    for r in res:
        print(f"{'PASS' if r.ok else 'FAIL'}  rank {r.rank or '-':>2} {r.via:<8}  {r.query}  ->  {r.expect}")
    from app.ingestion.embedder import get_embedder

    used = get_embedder().name
    if get_settings().embedder != "hash" and used == "hash":
        print(f"\nbge-m3 was configured but did not load (fell back to the hash embedder): not a {a.set} score")
        return 2
    passed = sum(r.ok for r in res)
    need = len(res) if a.min is None else a.min
    print(f"\n{passed}/{len(res)} queries found their document in the top {spec.get('top', 3)} (need {need})")
    if a.summary:
        with open(a.summary, "a", encoding="utf-8") as f:
            f.write(f"| {a.set} | {used} | {passed}/{len(res)} | {need} |\n")
    return 0 if passed >= need else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
