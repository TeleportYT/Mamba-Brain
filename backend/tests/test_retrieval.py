"""Markdown + knowledge-pack ingestion, hybrid (keyword + semantic) search and the golden retrieval set."""

from pathlib import Path

import pytest

from app.db import session_scope
from app.ingestion.embedder import Hit, _fuse, keyword_terms, search
from app.ingestion.parsers import front_matter, parse
from app.ingestion.smb_watcher import SAMPLE_DOCS, LocalSource, MultiSource, PackSource, index_once
from app.retrieval import load, run

PACK = Path(__file__).parent / "fixtures" / "knowledge-pack"


def test_markdown_sections_carry_heading_and_scope():
    d = parse("10-fault-codes-tca.md", (PACK / "aci" / "10-fault-codes-tca.md").read_bytes())
    assert d.doc_type == "md" and d.title == "Troubleshoot ACI Fault Codes (TCA / Hardware Counters)"
    heads = [s.meta.get("heading") for s in d.sections]
    assert heads == ["Fault F199144", "Fault F93241"]  # the '#' line inside the code block is not a heading
    m = d.sections[0].meta
    assert m["product"] == "Cisco ACI / APIC" and m["version"] == "5.x / 6.x" and m["doc_type"] == "troubleshooting"
    assert d.sections[0].text.startswith("## Fault F199144\n")
    assert "show system internal epm prefix count" in d.sections[0].text
    assert "Source:" not in d.full_text  # HTML comments dropped


def test_front_matter_tolerates_bad_or_missing_header():
    assert front_matter("# Just a page\n\ntext") == ({}, "# Just a page\n\ntext")
    meta, body = front_matter("---\ntitle: [unclosed\n---\nbody")
    assert meta == {} and body == "body"
    d = parse("plain.md", b"# Plain page\n\nSome text.")
    assert d.title == "Plain page" and d.sections[0].text == "# Plain page\nSome text."


def test_pack_source_skips_repo_files():
    names = {Path(f.path).relative_to(PACK).as_posix() for f in PackSource(PACK).walk()}
    assert names == {"aci/10-fault-codes-tca.md", "aci/03-l3out.md", "avi/07-gslb-troubleshooting.md"}


def test_keyword_terms():
    assert keyword_terms("What does fault F0532 mean on the leaf?") == ["f0532", "fault", "mean", "leaf"]
    assert keyword_terms("מה זה F0532") == ["f0532"]


def test_fusion_prefers_hits_in_both_lists():
    def h(i, via="semantic"):
        return Hit(i, i, f"p{i}", "", "", {}, 0.5, via)

    fused = _fuse([h(1), h(2), h(3)], [h(3, "keyword"), h(4, "keyword")], k=4)
    assert fused[0].chunk_id == 3 and fused[0].via == "both"


@pytest.fixture
async def demo_index():
    async with session_scope() as s:
        await index_once(s, MultiSource([LocalSource(SAMPLE_DOCS), PackSource(PACK)]))
    yield
    async with session_scope() as s:  # leave the shared test DB as the other tests expect it
        await index_once(s, LocalSource(SAMPLE_DOCS))


async def test_exact_fault_code_found_by_keyword(demo_index):
    async with session_scope() as s:
        hits = await search(s, "F199144", k=3)
    assert hits and hits[0].path.endswith("10-fault-codes-tca.md") and hits[0].via == "exact"
    assert hits[0].meta.get("heading") == "Fault F199144"


async def test_golden_retrieval_set(demo_index):
    async with session_scope() as s:
        res = await run(load("demo"), s)
    missed = [(r.query, r.expect) for r in res if not r.ok]
    assert not missed, missed


def test_pack_set_includes_the_packs_own_golden_queries(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "knowledge_pack_dir", str(PACK))
    qs = [q.get("q") or q.get("query") for q in load("pack")["queries"]]
    assert "GSLB follower site" in qs and len(qs) > 1
