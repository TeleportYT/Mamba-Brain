"""Local embeddings (BAAI/bge-m3, 1024-d, Hebrew+English cross-lingual) + pgvector upsert/search.

Zero external tokens: the model runs in-process. `MAMBA_EMBEDDER=hash` swaps in
a tiny deterministic embedder for dev/CI where the 2.3 GB model isn't wanted.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from sqlalchemy import delete, select, text
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.ingestion.parsers import ParsedDoc
from app.models import DocChunk, Document

log = logging.getLogger("mamba.embedder")

CHUNK_CHARS = 1200
OVERLAP_CHARS = 200


class Embedder(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class BgeM3Embedder:
    dim = 1024

    def __init__(self, model_name: str = "BAAI/bge-m3", device: str | None = None):
        from sentence_transformers import SentenceTransformer

        self.model = SentenceTransformer(model_name, device=device)

    def embed(self, texts: list[str]) -> list[list[float]]:
        vecs = self.model.encode(texts, batch_size=16, normalize_embeddings=True, show_progress_bar=False)
        return [v.tolist() for v in vecs]


class HashEmbedder:
    """Character-trigram feature hashing. Not semantic, but deterministic and
    good enough for keyword-ish retrieval in tests and demo mode."""

    dim = 1024

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * self.dim
            norm_t = re.sub(r"\s+", " ", t.lower())
            for tok in re.findall(r"\w+", norm_t):
                grams = [tok] + [tok[i:i + 3] for i in range(max(1, len(tok) - 2))]
                for g in grams:
                    h = int.from_bytes(hashlib.blake2b(g.encode(), digest_size=8).digest(), "little")
                    v[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


@lru_cache
def get_embedder() -> Embedder:
    name = get_settings().embedder
    if name == "hash":
        return HashEmbedder()
    try:
        return BgeM3Embedder()
    except ImportError:
        log.warning("sentence-transformers not installed (build with INSTALL_ML=true); using hash embedder")
        return HashEmbedder()


@dataclass
class Chunk:
    text: str
    meta: dict


def chunk(doc: ParsedDoc) -> list[Chunk]:
    out: list[Chunk] = []
    for sec in doc.sections:
        t = sec.text.strip()
        if not t:
            continue
        if len(t) <= CHUNK_CHARS:
            out.append(Chunk(t, sec.meta))
            continue
        start = 0
        while start < len(t):
            end = min(len(t), start + CHUNK_CHARS)
            # prefer to break on a paragraph / sentence boundary
            cut = max(t.rfind("\n", start, end), t.rfind(". ", start, end))
            if end < len(t) and cut > start + CHUNK_CHARS // 2:
                end = cut + 1
            out.append(Chunk(t[start:end].strip(), sec.meta))
            if end >= len(t):
                break
            start = max(end - OVERLAP_CHARS, start + 1)
    return out


async def upsert_document(session: AsyncSession, doc_row: Document, parsed: ParsedDoc) -> int:
    chunks = chunk(parsed)
    header = f"[{parsed.title}] "
    vecs = await asyncio.to_thread(get_embedder().embed, [header + c.text for c in chunks]) if chunks else []
    if doc_row.id is not None:
        await session.exec(delete(DocChunk).where(DocChunk.document_id == doc_row.id))  # type: ignore[arg-type]
    session.add(doc_row)
    await session.flush()
    for i, (c, v) in enumerate(zip(chunks, vecs, strict=True)):
        session.add(DocChunk(document_id=doc_row.id, ordinal=i, text=c.text, meta=c.meta, embedding=v))
    doc_row.chunk_count = len(chunks)
    await session.commit()
    return len(chunks)


@dataclass
class Hit:
    chunk_id: int
    document_id: int
    path: str
    title: str
    text: str
    meta: dict
    score: float


async def search(session: AsyncSession, query: str, k: int = 6) -> list[Hit]:
    qv = (await asyncio.to_thread(get_embedder().embed, [query]))[0]
    dialect = session.bind.dialect.name if session.bind is not None else ""
    if dialect == "postgresql":
        rows = (await session.execute(
            text(
                "SELECT c.id, c.document_id, d.path, d.title, c.text, c.meta, "
                "1 - (c.embedding <=> CAST(:q AS vector)) AS score "
                "FROM docchunk c JOIN document d ON d.id = c.document_id "
                "ORDER BY c.embedding <=> CAST(:q AS vector) LIMIT :k"
            ),
            {"q": str(qv), "k": k},
        )).all()
        return [Hit(r[0], r[1], r[2], r[3], r[4], r[5] or {}, float(r[6])) for r in rows]
    # Fallback (sqlite tests): brute-force cosine
    rows = (await session.exec(select(DocChunk, Document).join(Document))).all()
    scored = []
    for c, d in rows:
        if not c.embedding:
            continue
        s = sum(a * b for a, b in zip(qv, c.embedding, strict=False))
        scored.append(Hit(c.id, d.id, d.path, d.title, c.text, c.meta or {}, s))
    scored.sort(key=lambda h: h.score, reverse=True)
    return scored[:k]
