from pathlib import Path

from app.ingestion.embedder import HashEmbedder, chunk
from app.ingestion.parsers import decode_text, parse

SAMPLES = Path(__file__).resolve().parents[1] / "sample_docs"


def test_all_samples_parse():
    for p in SAMPLES.rglob("*.*"):
        d = parse(p.name, p.read_bytes())
        assert d.sections and d.full_text.strip(), p


def test_vsdx_graph():
    d = parse("t.vsdx", (SAMPLES / "HLD" / "Fabric-Topology-Pod1.vsdx").read_bytes())
    meta = d.sections[0].meta
    assert meta["page"] == "Fabric Pod-1"
    assert {"from": "leaf-101", "to": "spine-201", "label": "eth1/49"} in meta["edges"]


def test_cp1255_hebrew():
    raw = "שינוי בחוזה דורש rollback".encode("cp1255")
    assert decode_text(raw) == "שינוי בחוזה דורש rollback"
    d = parse("x.txt", raw)
    assert d.language in ("he", "mixed")


def test_utf8_bom():
    assert decode_text("﻿hello".encode()) == "hello"


def test_chunking_and_hash_embedder():
    d = parse("a.txt", ("word " * 1000).encode())
    chunks = chunk(d)
    assert len(chunks) > 1 and all(len(c.text) <= 1300 for c in chunks)
    v = HashEmbedder().embed(["EPG_WEB contract"])[0]
    assert len(v) == 1024 and abs(sum(x * x for x in v) - 1) < 1e-6
