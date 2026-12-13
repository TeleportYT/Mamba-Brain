"""Read-only SMB share scanner with SHA-256 change detection.

Only ever opens files with mode "rb"; never creates, renames, or deletes on the
share. Grant the SMB service account share-level Read only.

OpenBao secret `secret/mamba/smb` keys: username, password  (DOMAIN\\user or UPN)
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_secrets, get_settings
from app.events import get_bus
from app.ingestion.embedder import upsert_document
from app.ingestion.parsers import SUPPORTED, parse
from app.models import Document

log = logging.getLogger("mamba.smb")
MAX_BYTES = 80 * 1024 * 1024
SAMPLE_DOCS = Path(__file__).resolve().parents[2] / "sample_docs"


@dataclass
class FileInfo:
    path: str  # canonical display path
    size: int
    mtime: datetime


class Source(Protocol):
    def walk(self) -> Iterator[FileInfo]: ...
    def read(self, path: str) -> bytes: ...


class SmbSource:
    def __init__(self, server: str, share: str, roots: list[str], username: str, password: str):
        import smbclient

        self._smb = smbclient
        self.base = rf"\\{server}\{share}"
        self.roots = roots
        smbclient.register_session(server, username=username, password=password, encrypt=True)

    def walk(self) -> Iterator[FileInfo]:
        stack = [rf"{self.base}\{r}" for r in self.roots] or [self.base]
        while stack:
            d = stack.pop()
            try:
                entries = list(self._smb.scandir(d))
            except OSError as exc:
                log.warning("scandir %s failed: %s", d, exc)
                continue
            for e in entries:
                if e.name.startswith(("~$", ".")):
                    continue
                if e.is_dir():
                    stack.append(e.path)
                elif os.path.splitext(e.name)[1].lower() in SUPPORTED:
                    st = e.stat()
                    yield FileInfo(e.path, st.st_size, datetime.fromtimestamp(st.st_mtime, UTC))

    def read(self, path: str) -> bytes:
        with self._smb.open_file(path, mode="rb", share_access="rwd") as f:  # read-only open
            return f.read()


class LocalSource:
    """Demo / air-gapped mode: index a local (mounted read-only) directory."""

    def __init__(self, root: Path):
        self.root = root

    def walk(self) -> Iterator[FileInfo]:
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and p.suffix.lower() in SUPPORTED and not p.name.startswith(("~$", ".")):
                st = p.stat()
                yield FileInfo(str(p), st.st_size, datetime.fromtimestamp(st.st_mtime, UTC))

    def read(self, path: str) -> bytes:
        return Path(path).read_bytes()


class PackSource(LocalSource):
    """The Mamba-Knowledge pack: its topic folders only. The repo's own files (README, schema docs, page
    templates, tooling, tests) are not knowledge and would only add noise to search."""

    SKIP_DIRS = {"docs", "mcp", "scripts", "templates", "tests", "_raw", "dist"}

    def walk(self) -> Iterator[FileInfo]:
        for fi in super().walk():
            rel = Path(fi.path).relative_to(self.root)
            if len(rel.parts) < 2 or rel.parts[0] in self.SKIP_DIRS or any(p.startswith(".") for p in rel.parts):
                continue
            yield fi


class MultiSource:
    """Several sources indexed as one (paths stay unique: each source has its own root)."""

    def __init__(self, sources: list[Source]):
        self.sources = sources
        self._owner: dict[str, Source] = {}

    def walk(self) -> Iterator[FileInfo]:
        for src in self.sources:
            for fi in src.walk():
                self._owner[fi.path] = src
                yield fi

    def read(self, path: str) -> bytes:
        return self._owner[path].read(path)


def knowledge_pack() -> PackSource | None:
    root = Path(get_settings().knowledge_pack_dir)
    try:
        return PackSource(root) if root.is_dir() and any(root.iterdir()) else None
    except OSError:
        return None


def _primary_source() -> Source:
    s = get_settings()
    local = os.environ.get("MAMBA_LOCAL_DOCS_DIR")
    if local:
        return LocalSource(Path(local))
    if s.demo_mode:
        return LocalSource(SAMPLE_DOCS)
    sec = get_secrets().read("smb")
    return SmbSource(s.smb_server, s.smb_share, s.smb_path_list, sec["username"], sec["password"])


def default_source() -> Source:
    primary = _primary_source()
    pack = knowledge_pack()
    return MultiSource([primary, pack]) if pack else primary


@dataclass
class IndexStats:
    scanned: int = 0
    indexed: int = 0
    unchanged: int = 0
    removed: int = 0
    failed: int = 0


async def index_once(session: AsyncSession, source: Source | None = None) -> IndexStats:
    source = source or default_source()
    stats = IndexStats()
    known = {d.path: d for d in (await session.exec(select(Document))).all() if not d.path.startswith("memory://")}
    seen: set[str] = set()
    for fi in source.walk():
        stats.scanned += 1
        seen.add(fi.path)
        if fi.size > MAX_BYTES:
            continue
        existing = known.get(fi.path)
        # cheap pre-check: same size+mtime => skip without reading
        if existing and existing.size_bytes == fi.size and existing.mtime == fi.mtime:
            stats.unchanged += 1
            continue
        try:
            data = source.read(fi.path)
            digest = hashlib.sha256(data).hexdigest()
            if existing and existing.sha256 == digest:
                existing.mtime, existing.size_bytes = fi.mtime, fi.size
                session.add(existing)
                await session.commit()
                stats.unchanged += 1
                continue
            parsed = await asyncio.to_thread(parse, fi.path, data)  # Docling on a big PDF takes a while
            row = existing or Document(path=fi.path, sha256=digest, doc_type=parsed.doc_type)
            row.sha256, row.doc_type, row.title, row.language = digest, parsed.doc_type, parsed.title, parsed.language
            row.size_bytes, row.mtime = fi.size, fi.mtime
            row.indexed_at, row.error = datetime.now(UTC), ""
            await upsert_document(session, row, parsed)
            stats.indexed += 1
            await get_bus().publish("doc.indexed", {"path": fi.path, "title": parsed.title})
        except Exception as exc:
            log.exception("index %s failed", fi.path)
            await session.rollback()
            stats.failed += 1
            row = existing or Document(path=fi.path, sha256="", doc_type=fi.path.rsplit(".", 1)[-1])
            row.error = str(exc)[:500]
            session.add(row)
            await session.commit()
    for path, d in known.items():
        if path not in seen:
            from sqlalchemy import delete

            from app.models import DocChunk

            await session.exec(delete(DocChunk).where(DocChunk.document_id == d.id))  # type: ignore[arg-type]
            await session.delete(d)
            stats.removed += 1
    await session.commit()
    return stats
