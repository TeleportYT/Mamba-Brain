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
    name: str  # stored with every document: vectors of two embedders must never be mixed

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class BgeM3Embedder:
    """Loads bge-m3 from a local directory only. HF_HUB_OFFLINE is forced so a
    missing model fails loudly instead of silently trying the internet."""

    dim = 1024
    name = "bge-m3"

    def __init__(self, model_path: str, device: str | None = None):
        import os

        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        from pathlib import Path

        if not (Path(model_path) / "config.json").is_file():
            raise FileNotFoundError(
                f"bge-m3 not found at {model_path}. Copy the model directory from the offline bundle "
                "(offline/build-bundle.sh) or set MAMBA_EMBEDDER_PATH.")
        from sentence_transformers import SentenceTransformer

        self.model = SentenceTransformer(model_path, device=device or None, local_files_only=True)

    def embed(self, texts: list[str]) -> list[list[float]]:
        vecs = self.model.encode(texts, batch_size=16, normalize_embeddings=True, show_progress_bar=False)
        return [v.tolist() for v in vecs]


class HashEmbedder:
    """Character-trigram feature hashing. Not semantic, but deterministic and
    good enough for keyword-ish retrieval in tests and demo mode."""

    dim = 1024
    name = "hash"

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


# Why this process runs on the hash embedder although bge-m3 is configured ("" = no fallback).
FALLBACK_REASON = ""


@lru_cache
def get_embedder() -> Embedder:
    global FALLBACK_REASON
    s = get_settings()
    if s.embedder == "hash":
        return HashEmbedder()
    try:
        return BgeM3Embedder(s.embedder_path, s.embedder_device)
    except Exception as exc:
        # Degrade loudly rather than crash: the health page and the worker's heartbeat show it in red, and
        # documents indexed meanwhile are marked "hash" and re-embedded once bge-m3 loads again.
        FALLBACK_REASON = f"{type(exc).__name__}: {exc}"[:300]
        log.error("bge-m3 unavailable (%s); falling back to the hash embedder", exc)
        return HashEmbedder()


def embedder_status(load: bool = False) -> dict:
    """What this process embeds with. `load=False` never loads the model just to answer (it can take a while):
    `active` is then None until something has used it."""
    s = get_settings()
    loaded = get_embedder.cache_info().currsize > 0
    active = get_embedder().name if (loaded or load) else None
    return {"configured": "hash" if s.embedder == "hash" else "bge-m3", "active": active,
            "fallback": FALLBACK_REASON, "ok": active is None or not FALLBACK_REASON}


def _embed_text(title: str, text: str, meta: dict, g) -> str:
    """What is embedded for a chunk: title and heading path give a short chunk its context, plus what the
    scope's names mean, so "the payments tenant" lands near ORION's chunks."""
    from app.ingestion.onprem import SCOPE_KEYS

    h = meta.get("heading")
    means = "; ".join(f"{meta[k]} = {m}" for k in SCOPE_KEYS if meta.get(k) and (m := g.meaning_of(meta[k])))
    return f"[{title}{' > ' + h if h else ''}]{' (' + means + ')' if means else ''} " + text


REEMBED_BATCH = 64


async def reembed_stale(session: AsyncSession, max_chunks: int = 4000) -> dict[str, int]:
    """Re-embed documents whose vectors were made by another embedder than the configured one.

    Uses the chunk text already stored (no file is read or parsed again), at most `max_chunks` per call so a
    big index converts over a few syncs instead of one long one. Does nothing while this process runs on a
    fallback: that would turn good bge-m3 vectors into hash ones."""
    from app.ingestion import glossary

    emb = get_embedder()
    st = embedder_status()
    if emb.name != st["configured"]:
        return {"documents": 0, "chunks": 0, "waiting": 0}
    stale = (await session.exec(select(Document).where(Document.embedder != emb.name))).scalars().all()  # type: ignore[arg-type]
    g = glossary.get()
    docs = chunks = 0
    for d in stale:
        rows = (await session.exec(select(DocChunk).where(DocChunk.document_id == d.id)
                                   .order_by(DocChunk.ordinal))).scalars().all()  # type: ignore[arg-type]
        if chunks and chunks + len(rows) > max_chunks:
            break
        for i in range(0, len(rows), REEMBED_BATCH):
            part = rows[i:i + REEMBED_BATCH]
            vecs = await asyncio.to_thread(emb.embed, [_embed_text(d.title, c.text, c.meta or {}, g) for c in part])
            for c, v in zip(part, vecs, strict=True):
                c.embedding = v
                session.add(c)
        d.embedder = emb.name
        session.add(d)
        await session.commit()
        docs += 1
        chunks += len(rows)
    if docs:
        log.info("re-embedded %d document(s), %d chunk(s) with %s", docs, chunks, emb.name)
    return {"documents": docs, "chunks": chunks, "waiting": len(stale) - docs}


async def documents_by_embedder(session: AsyncSession) -> dict[str, int]:
    from sqlalchemy import func

    rows = (await session.exec(select(Document.embedder, func.count()).group_by(Document.embedder))).all()
    return {(e or "unknown"): n for e, n in rows}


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
    from app.ingestion import glossary
    from app.ingestion.onprem import scope_line

    chunks = chunk(parsed)
    g = glossary.get()
    for c in chunks:  # the scope label is part of the text: keyword search finds the file by its tenant/env
        line = scope_line(c.meta)
        if line and not c.text.startswith("[scope]"):
            c.text = f"{line}\n{c.text}"

    emb = get_embedder()
    vecs = await asyncio.to_thread(emb.embed, [_embed_text(parsed.title, c.text, c.meta, g) for c in chunks]) \
        if chunks else []
    doc_row.embedder = emb.name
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
    score: float  # cosine similarity to the query (0..1); the ranking itself is the hybrid fusion below
    via: str = "semantic"  # semantic | keyword | both | exact (holds the rare identifier the query names)


# ------------------------------------------------------------------ hybrid search --- #
# Vectors find meaning ("uplink keeps flapping"); keywords find exact strings that embeddings blur: fault codes
# (F199144), CLI commands, error text, object names. Both lists are fused by reciprocal rank (RRF), so a chunk
# near the top of either list surfaces, and one near the top of both wins.
POOL = 40  # candidates taken from each list before fusion
RRF_K = 60
MAX_TERMS = 12
COMMON_DF = 0.3  # a term in more than this share of chunks says little (acts as a stop word)
_STOP = frozenset("""a an and are as at be by can do does for from has have how i if in is it its me my of on or our
should so that the their there this to was we what when where which who why will with you your
את של על עם זה זו מה איך למה האם יש אין אני אנחנו הוא היא לא כן או גם כי אם""".split())
_WORD = re.compile(r"\w+")
# a query term keeps its joined parts: vol-pay-01, leaf-301, 10.20.1.10, eth1/1 are one name, not three words
_TERM = re.compile(r"\w+(?:[-./:]\w+)*")


def keyword_terms(query: str) -> list[str]:
    """Distinct query words worth matching on, identifiers (with a digit) first."""
    seen: list[str] = []
    for w in _TERM.findall(query.lower()):
        if w in _STOP or (len(w) < 2 and not w.isdigit()) or w in seen:
            continue
        seen.append(w)
    seen.sort(key=lambda w: not any(ch.isdigit() for ch in w))
    return seen[:MAX_TERMS]


def _weight(term: str, df: int, n: int, name: bool = False) -> float:
    idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
    return idf * (2.0 if name or any(ch.isdigit() for ch in term) else 1.0)


def query_terms(query: str, named: list | None = None) -> tuple[list[str], dict[str, list[str]]]:
    """Keyword terms of the query, and for each one the strings that count as it. A site-glossary name the query
    uses (by name or alias) becomes one term, matched by any of its variants and treated as an identifier."""
    terms = keyword_terms(query)
    variants: dict[str, list[str]] = {}
    for t in named or []:
        vs = [v.lower() for v in t.variants if v.strip()]
        used = [v for v in vs if re.search(rf"(?<![\w-]){re.escape(v)}(?![\w-])", query.lower())]
        parts = {w for v in used for w in _WORD.findall(v)}
        terms = [w for w in terms if w not in parts and w not in vs]
        variants[t.name.lower()] = vs
    names = list(variants)
    return (names + terms)[:MAX_TERMS], variants


def _fuse(*ranked: list[Hit], k: int) -> list[Hit]:
    score: dict[int, float] = {}
    best: dict[int, Hit] = {}
    for lst in ranked:
        for rank, h in enumerate(lst):
            score[h.chunk_id] = score.get(h.chunk_id, 0.0) + 1.0 / (RRF_K + rank + 1)
            if h.chunk_id in best and best[h.chunk_id].via != h.via:
                best[h.chunk_id].via = "both"
            best.setdefault(h.chunk_id, h)
    order = sorted(score, key=lambda c: score[c], reverse=True)
    return [best[c] for c in order[:k]]


async def search(session: AsyncSession, query: str, k: int = 6) -> list[Hit]:
    """Hybrid search over the indexed documents and approved knowledge: semantic + keyword, fused."""
    from app.ingestion import glossary
    from app.ingestion.onprem import SCOPE_KEYS

    named = glossary.get().find(query)
    # the semantic side also hears what the site's names mean ("ORION" -> "payments tenant, PCI")
    vq = query + "".join(f"\n{t.name}: {t.meaning}" for t in named if t.meaning)
    qv = (await asyncio.to_thread(get_embedder().embed, [vq]))[0]
    terms, variants = query_terms(query, named)
    dialect = session.bind.dialect.name if session.bind is not None else ""
    if dialect == "postgresql":
        vec = await _vector_pg(session, qv, POOL)
        kw, exact = await _keyword_pg(session, qv, terms, POOL, variants) if terms else ([], 0)
    else:
        vec, kw, exact = await _search_py(session, qv, terms, POOL, variants)
    # A rare identifier in the question (a fault code, an object name with a number) or a site name from the
    # glossary is what the engineer is asking about: chunks that contain it lead, in up to half the slots; the
    # fused list fills the rest.
    # Among those, files scoped to a named site term (its folder's _mamba.yaml) come before files that merely
    # mention it, and the glossary's own entry comes last (the answer gets the meaning anyway).
    names = {t.name.lower() for t in named}

    def about(h: Hit) -> tuple[bool, bool]:
        scoped = any(str(h.meta.get(key, "")).lower() in names for key in SCOPE_KEYS)
        return "glossary" in h.meta, not scoped

    pinned = sorted(kw[:exact], key=about)[:max(1, k // 2)]
    for h in pinned:
        h.via = "exact"
    ids = {h.chunk_id for h in pinned}
    rest = _fuse([h for h in vec if h.chunk_id not in ids], [h for h in kw if h.chunk_id not in ids], k=k)
    return (pinned + rest)[:k]


def _identifiers(terms: list[str], dfs, total: int, names=()) -> list[int]:
    """Indexes of the terms that are identifiers: site-glossary names, and rare terms with a digit."""
    return [i for i, t in enumerate(terms) if dfs[i] and (t in names or (
        any(ch.isdigit() for ch in t) and dfs[i] <= max(20, total * 0.002)))]


_COLS = ("SELECT c.id, c.document_id, d.path, d.title, c.text, c.meta, "
         "1 - (c.embedding <=> CAST(:q AS vector)) AS score FROM docchunk c JOIN document d ON d.id = c.document_id ")


async def _vector_pg(session: AsyncSession, qv: list[float], n: int) -> list[Hit]:
    rows = (await session.execute(text(_COLS + "ORDER BY c.embedding <=> CAST(:q AS vector) LIMIT :n"),
                                  {"q": str(qv), "n": n})).all()
    return [Hit(r[0], r[1], r[2], r[3], r[4], r[5] or {}, float(r[6])) for r in rows]


async def _keyword_pg(session: AsyncSession, qv: list[float], terms: list[str], n: int,
                      variants: dict[str, list[str]] | None = None) -> tuple[list[Hit], int]:
    """Keyword hits (best first) and how many of the first ones contain every identifier of the query."""
    variants = variants or {}
    params: dict = {"q": str(qv), "n": n}
    tsq = []
    for i, t in enumerate(terms):
        vs = variants.get(t, [t])
        params |= {f"t{i}_{j}": v for j, v in enumerate(vs)}
        tsq.append("(" + " || ".join(f"plainto_tsquery('simple', :t{i}_{j})" for j in range(len(vs))) + ")")
    df_sql = ", ".join(f"count(*) FILTER (WHERE tsv @@ {q})" for q in tsq)
    try:
        async with session.begin_nested():  # a missing column must not poison the caller's transaction
            total = (await session.execute(text("SELECT count(*) FROM docchunk"))).scalar() or 0
            dfs = (await session.execute(text(f"SELECT {df_sql} FROM docchunk WHERE tsv @@ ({' || '.join(tsq)})"),
                                         params)).one()
    except Exception as exc:  # migration 0002 not applied: vector search alone still works
        log.warning("keyword search unavailable: %s", exc)
        return [], 0
    keep = [i for i, df in enumerate(dfs)
            if df and (df <= COMMON_DF * total or len(terms) == 1 or terms[i] in variants)]
    if not keep:
        return [], 0
    idents = _identifiers(terms, dfs, total, variants)
    exact = f"(c.tsv @@ ({' && '.join(tsq[i] for i in idents)}))::int" if idents else "0"
    # IDF-weighted term presence (a chunk holding the rare terms wins over one repeating common ones), then
    # density of all kept terms as the tie-break
    rank = " + ".join(f"{_weight(terms[i], dfs[i], total, terms[i] in variants):.4f} * (c.tsv @@ {tsq[i]})::int"
                      for i in keep)
    match = " || ".join(tsq[i] for i in keep)
    cols = _COLS.replace(" AS score ", f" AS score, {exact} AS exact ")
    rows = (await session.execute(text(cols + f"WHERE c.tsv @@ ({match}) ORDER BY exact DESC, {rank} DESC, "
                                              f"ts_rank_cd(c.tsv, ({match}), 1) DESC LIMIT :n"),
                                  params)).all()
    hits = [Hit(r[0], r[1], r[2], r[3], r[4], r[5] or {}, float(r[6]), "keyword") for r in rows]
    return hits, sum(1 for r in rows if r[7])


def _count(ws: list[str], phrase: list[str]) -> int:
    """Occurrences of a word sequence in a token list."""
    if len(phrase) == 1:
        return ws.count(phrase[0])
    n = len(phrase)
    return sum(1 for i in range(len(ws) - n + 1) if ws[i:i + n] == phrase) if phrase else 0


async def _search_py(session: AsyncSession, qv: list[float], terms: list[str], n: int,
                     variants: dict[str, list[str]] | None = None) -> tuple[list[Hit], list[Hit], int]:
    """Same two lists without Postgres (sqlite tests and demos): brute-force cosine and BM25."""
    variants = variants or {}
    rows = (await session.exec(select(DocChunk, Document).join(Document))).all()
    hits, toks = [], []
    for c, d in rows:
        if not c.embedding:
            continue
        s = sum(a * b for a, b in zip(qv, c.embedding, strict=False))
        hits.append(Hit(c.id, d.id, d.path, d.title, c.text, c.meta or {}, s))
        toks.append(_WORD.findall(c.text.lower()))
    vec = sorted(hits, key=lambda h: h.score, reverse=True)[:n]
    if not terms or not hits:
        return vec, [], 0
    phrases = {t: [_WORD.findall(v) for v in variants.get(t, [t])] for t in terms}

    def tf(t: str, ws: list[str]) -> int:
        return sum(_count(ws, p) for p in phrases[t])

    total = len(hits)
    avg = sum(len(t) for t in toks) / total or 1.0
    df = {t: sum(1 for ws in toks if tf(t, ws)) for t in terms}
    keep = [t for t in terms if df[t] and (df[t] <= COMMON_DF * total or len(terms) == 1 or t in variants)]
    idents = [terms[i] for i in _identifiers(terms, [df[t] for t in terms], total, variants)]
    scored = []
    for h, ws in zip(hits, toks, strict=True):
        s = 0.0
        for t in keep:
            f = tf(t, ws)
            if f:
                s += _weight(t, df[t], total, t in variants) * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * len(ws) / avg))
        if s > 0:
            scored.append((bool(idents) and all(tf(t, ws) for t in idents), s, h))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    kw = [Hit(h.chunk_id, h.document_id, h.path, h.title, h.text, h.meta, h.score, "keyword")
          for _, _, h in scored[:n]]
    return vec, kw, sum(1 for e, _, _ in scored[:n] if e)
