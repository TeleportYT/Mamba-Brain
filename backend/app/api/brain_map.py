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


def _pca3(vecs: list[list[float]], iters: int = 14) -> list[tuple[float, float, float]]:
    """Top-3 principal components by power iteration with deflation."""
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
    pts = [tuple(sum(a * b for a, b in zip(row, c, strict=False)) for c in comps) for row in X]
    scale = max((max(abs(p[0]), abs(p[1]), abs(p[2])) for p in pts), default=1.0) or 1.0
    return [(p[0] / scale, p[1] / scale, p[2] / scale) for p in pts]


def _connectors() -> list[dict[str, Any]]:
    from app.connectors.aci_apic import configured_sites

    s = get_settings()
    host = lambda u: urlparse(u).hostname or u  # noqa: E731  (host only: no paths or credentials)
    out = [{"kind": "aci", "name": f"APIC {name}", "host": host(url), "job": "aci_critical"}
           for name, url in configured_sites()]
    out.append({"kind": "avi", "name": "Avi Controller", "host": host(s.avi_url), "job": "avi_critical"})
    out.append({"kind": "grafana", "name": "Grafana", "host": host(s.grafana_url), "job": ""})
    out.append({"kind": "smb", "name": f"Docs share {s.smb_share}", "host": s.smb_server, "job": "smb_index"})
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
        xyz = await asyncio.to_thread(_pca3, [r[2] for r in rows]) if len(rows) >= 4 else []
        _cache.update(key=key, points=[{"doc": r[1], "x": round(p[0], 4), "y": round(p[1], 4), "z": round(p[2], 4)}
                                       for r, p in zip(rows, xyz, strict=False)])

    jobs = {j.id: j for j in (await session.exec(select(WatcherJob))).all()}
    memory = (await session.exec(select(func.count()).select_from(MemoryProposal)
                                 .where(MemoryProposal.status == ProposalStatus.approved))).one()
    s = get_settings()
    connectors = []
    for c in _connectors():
        j = jobs.get(c["job"]) if c["job"] else None
        connectors.append({**c, "last_run": j.last_run if j else None, "status": (j.last_status if j else "") or "",
                           "enabled": j.enabled if j else True})
    return {
        "documents": [{"id": d.id, "title": d.title, "doc_type": d.doc_type, "language": d.language,
                       "chunks": d.chunk_count, "indexed_at": d.indexed_at, "error": d.error} for d in docs],
        "total_chunks": total_chunks,
        "points": _cache["points"],
        "embedder": s.embedder, "dims": 1024, "retrieval_k": 6,
        "llm": f"{s.llm_provider}:{s.llm_model}",
        "tools": [{"name": t["function"]["name"], "description": t["function"].get("description", "")} for t in tools],
        "connectors": connectors,
        "memory_approved": memory,
        "demo_mode": s.demo_mode,
    }
