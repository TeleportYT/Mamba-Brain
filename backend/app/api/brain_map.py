"""Read-only overview of what The Watcher knows and can reach, for the Brain page.

GET /api/brain/map returns the indexed documents, a 3-D layout of a sample of chunk
embeddings (PCA, so related chunks land near each other), the tools the model can call,
the connectors it reads from, and approved team memory. Nothing here calls a controller:
connector health comes from the watcher jobs' last runs. Pure Python, no new dependencies.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth.ad_ldap import Principal, current_user
from app.config import get_settings
from app.db import get_session
from app.models import DocChunk, Document, MemoryProposal, ProposalStatus, WatcherJob

router = APIRouter(prefix="/api")

MAX_POINTS = 600     # chunks drawn on the map; enough to show shape, cheap to project
_cache: dict[str, Any] = {"key": None, "points": []}


def _pca_basis(vecs: list[list[float]], iters: int = 14) -> tuple[list[float], list[list[float]]]:
    """Mean and top-3 principal components by power iteration with deflation."""
    n, d = len(vecs), len(vecs[0])
    mean = [sum(v[j] for v in vecs) / n for j in range(d)]
    X = [[v[j] - mean[j] for j in range(d)] for v in vecs]
    rnd = random.Random(42)
    comps: list[list[float]] = []
    for _ in range(3):
        w = [rnd.uniform(-1, 1) for _ in range(d)]
        for _ in range(iters):
            for c in comps:  # deflate: stay orthogonal to earlier components
                dot = sum(a * b for a, b in zip(w, c, strict=False))
                w = [a - dot * b for a, b in zip(w, c, strict=False)]
            xs = [sum(a * b for a, b in zip(row, w, strict=False)) for row in X]           # X w
            w = [0.0] * d
            for s, row in zip(xs, X, strict=False):                                         # X^T (X w)
                if s:
                    for j, a in enumerate(row):
                        w[j] += s * a
            norm = sum(a * a for a in w) ** 0.5 or 1.0
            w = [a / norm for a in w]
        comps.append(w)
    return mean, comps


def _project(vecs: list[list[float]], mean: list[float], comps: list[list[float]]) -> list[tuple[float, ...]]:
    return [tuple(sum((a - m) * b for a, m, b in zip(v, mean, c, strict=False)) for c in comps) for v in vecs]


def _unit(pts: list[tuple[float, ...]]) -> list[tuple[float, float, float]]:
    scale = max((max(abs(p[0]), abs(p[1]), abs(p[2])) for p in pts), default=1.0) or 1.0
    return [(p[0] / scale, p[1] / scale, p[2] / scale) for p in pts]


def _pca3(vecs: list[list[float]], iters: int = 14) -> list[tuple[float, float, float]]:
    """Sampled chunks in 3-D (the first three principal components, scaled into [-1, 1])."""
    mean, comps = _pca_basis(vecs, iters)
    return _unit(_project(vecs, mean, comps))


def _layout(sample: list[list[float]], doc_vecs: dict[int, list[float]]) -> tuple[list[dict], dict[int, list[float]]]:
    """One PCA basis from the chunk sample; every chunk in the sample and every document's centroid is placed in it,
    so a document sits among its own chunks. Documents are what the map draws: at thousands of chunks single
    stars stop meaning anything, while documents grouped by folder stay readable."""
    mean, comps = _pca_basis(sample)
    chunk_pts = _project(sample, mean, comps)
    ids = list(doc_vecs)
    doc_pts = _project([doc_vecs[i] for i in ids], mean, comps)
    allp = chunk_pts + doc_pts
    scale = max((max(abs(c) for c in p) for p in allp), default=1.0) or 1.0
    unit = lambda p: [round(c / scale, 4) for c in p]  # noqa: E731
    return [unit(p) for p in chunk_pts], {i: unit(p) for i, p in zip(ids, doc_pts, strict=False)}


DOC_CENTROID_CHUNKS = 4   # a document's place = the mean of its first few chunks (cheap at thousands of documents)


def _split(rel: str) -> list[str]:
    return [p for p in rel.replace("\\", "/").split("/") if p and p != "."]


def _placer(rows: list[Any]):
    """path -> (source name, folders from the source's root down to the file). Sources come from the Sources page,
    then the knowledge pack and the import folder; anything else is placed by its own parent folder."""
    from app import knowledge_sources as ks

    s = get_settings()
    roots: list[tuple[str, str, bool]] = []   # (prefix, name, case-insensitive)
    for r in rows or []:
        try:
            p, fold = ks.prefix(r)
        except Exception:  # noqa: BLE001  (an odd row must not break the map)
            continue
        roots.append((p, r.name, fold))
    roots.append((s.knowledge_pack_dir.rstrip("/") + "/", "Knowledge pack", False))
    roots.append((str(s.import_dir).rstrip("/") + "/", "Imports", False))
    roots.sort(key=lambda x: -len(x[0]))

    def place(path: str, doc_type: str) -> tuple[str, list[str]]:
        if doc_type == "memory" or path.startswith(("memory:", "learned:")):
            return "Team memory", []
        for p, name, fold in roots:
            if (path.casefold() if fold else path).startswith(p):
                rel = path[len(p):]
                return name, ([] if "viewpage.action" in p else _split(rel)[:-1])
        parts = _split(path)
        return "Other", parts[-2:-1]

    return place


def _connectors() -> list[dict[str, Any]]:
    from app.connectors.aci_apic import configured_sites

    s = get_settings()
    host = lambda u: (urlparse(u).hostname or u) if u else "not configured"  # noqa: E731  (host only, no credentials)
    out = [{"kind": "aci", "name": f"APIC {name}", "host": host(url), "job": "aci_critical"}
           for name, url in configured_sites()]
    out.append({"kind": "avi", "name": "Avi Controller", "host": host(s.avi_url), "job": "avi_critical"})
    out.append({"kind": "grafana", "name": "Grafana", "host": host(s.grafana_url), "job": ""})
    out.append({"kind": "smb", "name": f"Docs share {s.smb_share}", "host": s.smb_server or "not configured",
                "job": "smb_index"})
    return out


@router.get("/brain/map")
async def brain_map(_: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    try:  # live list: core + enabled integrations + config-only x_ tools (integrations backend)
        from app.engine.reasoning import active_tools
        tools = active_tools()
    except ImportError:  # older backend: the static list
        from app.engine.reasoning import TOOLS as tools

    docs = (await session.exec(select(Document).order_by(Document.indexed_at.desc()))).all()  # type: ignore
    total_chunks = (await session.exec(select(func.count()).select_from(DocChunk))).one()
    last = max((d.indexed_at for d in docs if d.indexed_at), default=None)
    key = (total_chunks, str(last))

    if _cache["key"] != key:
        ids = (await session.exec(select(DocChunk.id))).all()
        sample = sorted(random.Random(7).sample(list(ids), min(MAX_POINTS, len(ids))))
        rows = (await session.exec(select(DocChunk.id, DocChunk.document_id, DocChunk.embedding)
                                   .where(DocChunk.id.in_(sample)))).all() if sample else []  # type: ignore
        rows = [(cid, did, [float(x) for x in emb]) for cid, did, emb in rows if emb is not None and len(emb)]
        heads = (await session.exec(select(DocChunk.document_id, DocChunk.embedding)
                                    .where(DocChunk.ordinal < DOC_CENTROID_CHUNKS))).all()
        sums: dict[int, list[float]] = {}
        counts: dict[int, int] = {}
        for did, emb in heads:
            if emb is None or not len(emb):
                continue
            acc = sums.get(did)
            if acc is None:
                sums[did] = [float(x) for x in emb]
            else:
                for j, x in enumerate(emb):
                    acc[j] += float(x)
            counts[did] = counts.get(did, 0) + 1
        centroids = {d: [x / counts[d] for x in v] for d, v in sums.items()}
        if len(rows) >= 4:
            pts, doc_xyz = await asyncio.to_thread(_layout, [r[2] for r in rows], centroids)
        else:
            pts, doc_xyz = [], {}
        _cache.update(key=key, doc_xyz=doc_xyz,
                      points=[{"doc": r[1], "x": p[0], "y": p[1], "z": p[2]} for r, p in zip(rows, pts, strict=False)])

    jobs = {j.id: j for j in (await session.exec(select(WatcherJob))).all()}
    memory = (await session.exec(select(func.count()).select_from(MemoryProposal)
                                 .where(MemoryProposal.status == ProposalStatus.approved))).one()
    s = get_settings()
    connectors = []
    for c in _connectors():
        j = jobs.get(c["job"]) if c["job"] else None
        connectors.append({**c, "last_run": j.last_run if j else None, "status": (j.last_status if j else "") or "",
                           "enabled": j.enabled if j else True})
    try:
        from app import knowledge_sources as ks
        place = _placer(await ks.load_rows(session))
    except Exception:  # noqa: BLE001  (older table layout: place documents by their own folder)
        place = _placer([])
    doc_xyz = _cache.get("doc_xyz") or {}

    def doc(d: Document) -> dict[str, Any]:
        source, folders = place(d.path, d.doc_type)
        xyz = doc_xyz.get(d.id)
        return {"id": d.id, "title": d.title, "doc_type": d.doc_type, "language": d.language,
                "chunks": d.chunk_count, "indexed_at": d.indexed_at, "error": d.error,
                "source": source, "folders": folders, "xyz": xyz}

    return {
        "documents": [doc(d) for d in docs],
        "total_chunks": total_chunks,
        "points": _cache["points"],
        "embedder": s.embedder, "dims": 1024, "retrieval_k": 6,
        "llm": f"{s.llm_provider}:{s.llm_model}",
        "tools": [{"name": t["function"]["name"], "description": t["function"].get("description", "")} for t in tools],
        "connectors": connectors,
        "memory_approved": memory,
        "demo_mode": s.demo_mode,
    }
