"""Read-only SMB share scanner with SHA-256 change detection.

Only ever opens files with mode "rb"; never creates, renames, or deletes on the
share. Grant the SMB service account share-level Read only.

OpenBao secret `secret/mamba/smb` keys: username, password  (DOMAIN\\user or UPN)
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import ntpath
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
from app.ingestion.redact import redact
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


class Selection:
    """Which folders of a share or folder are read: `include` folders (none = all) minus `exclude` folders.
    Paths are relative to the root, '/' or '\\' separated; SMB compares without case."""

    def __init__(self, include=(), exclude=(), fold: bool = True):
        self.fold = fold
        self.inc = [self._n(x) for x in include if self._n(x)]
        self.exc = [self._n(x) for x in exclude if self._n(x)]

    def _n(self, rel: str) -> str:
        r = "/".join(p for p in str(rel or "").replace("\\", "/").split("/") if p and p != ".")
        return r.casefold() if self.fold else r

    @staticmethod
    def _under(rel: str, folder: str) -> bool:
        return rel == folder or rel.startswith(folder + "/")

    def selects(self, rel_file: str) -> bool:
        r = self._n(rel_file)
        if self.inc and not any(self._under(r, f) for f in self.inc):
            return False
        return not any(self._under(r, f) for f in self.exc)

    def pruned(self, rel_dir: str) -> bool:
        """True for a folder that is excluded (its whole subtree is skipped)."""
        r = self._n(rel_dir)
        return any(self._under(r, f) for f in self.exc)


class SmbSource:
    def __init__(self, server: str, share: str, roots: list[str], username: str, password: str,
                 exclude: list[str] | tuple = (), port: int = 445, formats: set[str] | None = None):
        import smbclient

        self._smb = smbclient
        self.base = rf"\\{server}\{share}"
        self.selection = Selection(roots, exclude, fold=True)
        self.roots = [r.replace("/", "\\").strip("\\") for r in roots if r.strip("/\\ ")]
        self.formats = formats or SUPPORTED
        self._cache: dict = {}  # this source's own SMB connections (two sources may use different logins)
        self._kw = {"username": username, "password": password, "port": int(port or 445),
                    "connection_cache": self._cache}
        smbclient.register_session(server, encrypt=True, **self._kw)
        # A share behind a DFS namespace is served by a referral target the library opens its own session to;
        # that session only authenticates with the client-wide defaults (handoff F2).
        smbclient.ClientConfig().set(username=username, password=password)
        self.enumerated: set[str] = set()  # directories listed in full during the last walk (casefolded)
        self.failed: set[str] = set()      # directories whose listing failed during the last walk
        self.failed_scans = 0

    def rel(self, path: str) -> str:
        return path[len(self.base):].lstrip("\\") if _key(path).startswith(_key(self.base)) else path

    def listdir(self, rel: str = "") -> list:
        """One folder's entries (for the Sources page's folder browser)."""
        d = self.base + ("\\" + rel.replace("/", "\\").strip("\\") if rel.strip("/\\") else "")
        return list(self._smb.scandir(d, **self._kw))

    def walk(self) -> Iterator[FileInfo]:
        self.enumerated, self.failed, self.failed_scans = set(), set(), 0
        stack = [rf"{self.base}\{r}" for r in self.roots] or [self.base]
        while stack:
            d = stack.pop()
            try:
                entries = list(self._smb.scandir(d, **self._kw))
            except OSError as exc:
                log.warning("scandir %s failed: %s", d, exc)
                self.failed.add(_key(d))
                self.failed_scans += 1
                continue
            self.enumerated.add(_key(d))
            for e in entries:
                if e.name.startswith(("~$", ".")):
                    continue
                if e.is_dir():
                    if not self.selection.pruned(self.rel(e.path)):
                        stack.append(e.path)
                elif os.path.splitext(e.name)[1].lower() in self.formats:
                    st = e.stat()
                    yield FileInfo(e.path, st.st_size, datetime.fromtimestamp(st.st_mtime, UTC))

    def owns(self, path: str) -> bool:
        return _key(path).startswith(_key(self.base) + "\\")

    def selects(self, path: str) -> bool:
        return self.owns(path) and self.selection.selects(self.rel(path))

    def covers(self, path: str) -> bool:
        """True when the last walk proves `path` is gone: the nearest ancestor the walk reached was listed in
        full. Every listed sub-folder is walked too, so a missing file (or a missing folder on its way) under a
        listed folder is really gone. A failed listing, or a path the walk never reached, proves nothing.
        A file outside the chosen folders is not wanted any more, so it may go too."""
        if not self.selection.selects(self.rel(path)):
            return True
        d = ntpath.dirname(path)
        while d:
            k = _key(d)
            if k in self.failed:
                return False
            if k in self.enumerated:
                return True
            up = ntpath.dirname(d)
            if k == _key(self.base) or _key(up) == k:
                return False
            d = up
        return False

    def read(self, path: str) -> bytes:
        with self._smb.open_file(path, mode="rb", share_access="rwd", **self._kw) as f:  # read-only open
            return f.read()

    def close(self) -> None:
        try:
            self._smb.reset_connection_cache(connection_cache=self._cache)
        except Exception:  # pragma: no cover - best effort
            pass


def _key(p: str) -> str:
    return p.rstrip("\\").casefold()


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
    FORMATS = {".docx", ".pptx", ".vsdx", ".pdf", ".txt", ".md", ".markdown"}  # the pack is curated pages

    def walk(self) -> Iterator[FileInfo]:
        for fi in super().walk():
            rel = Path(fi.path).relative_to(self.root)
            if Path(fi.path).suffix.lower() not in self.FORMATS:
                continue
            if len(rel.parts) < 2 or rel.parts[0] in self.SKIP_DIRS or any(p.startswith(".") for p in rel.parts):
                continue
            yield fi


class MultiSource:
    """Several sources indexed as one (paths stay unique: each source has its own root)."""

    def __init__(self, sources: list[Source]):
        self.sources = sources
        self._owner: dict[str, Source] = {}

    def walk(self) -> Iterator[FileInfo]:
        self._owner = {}
        for src in self.sources:
            for fi in src.walk():
                if fi.path in self._owner:  # two sources chose the same folder: the first one has it
                    continue
                self._owner[fi.path] = src
                yield fi

    def owner(self, path: str):
        return self._owner.get(path)

    def read(self, path: str) -> bytes:
        return self._owner[path].read(path)

    async def aprepare(self) -> None:
        for src in self.sources:
            if hasattr(src, "aprepare"):
                await src.aprepare()

    async def aread(self, path: str) -> bytes:
        src = self._owner[path]
        return await src.aread(path) if hasattr(src, "aread") else src.read(path)

    def close(self) -> None:
        for src in self.sources:
            if hasattr(src, "close"):
                src.close()

    async def aclose(self) -> None:
        for src in self.sources:
            if hasattr(src, "aclose"):
                await src.aclose()

    def scope(self, path: str) -> dict[str, str]:
        return _scope(self._owner[path], path)

    def scope_mtime(self, path: str) -> float:
        src = self._owner[path]
        return src.scope_mtime(path) if hasattr(src, "scope_mtime") else 0.0

    def is_data(self, path: str) -> bool:
        src = self._owner[path]
        return bool(getattr(src, "is_data", lambda _p: False)(path))


def _removal_protected(source, path: str) -> bool:
    """True when the walk did not prove `path` is gone, so its indexed copy must be kept (handoff F11).
    Share and Confluence sources can fail part-way, and a source that could not start at all (no login yet,
    server down) protects everything it owns; local, pack and import folders are listed directly.
    A path no source owns any more (its source was removed or narrowed) is not protected."""
    for src in getattr(source, "sources", None) or [source]:
        if hasattr(src, "covers") and src.owns(path) and not src.covers(path):
            return True
    return False


def _owner(source, path: str):
    return source.owner(path) if hasattr(source, "owner") else source


def _needs_review(source, path: str) -> bool:
    return bool(getattr(_owner(source, path), "review", False))


def _parse_for(source, path: str):
    src = _owner(source, path)
    return getattr(src, "parse", None) or parse


def _scope(src, path: str) -> dict[str, str]:
    return src.scope(path) if hasattr(src, "scope") else {}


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
    """Before the Sources page has its rows (first start, unit tests): the share (or the local docs folder), the
    knowledge pack and the import folder, from .env. One walk over all of them, because a file missing from the
    walk is removed from the index. Once seeded, app.knowledge_sources.build() is used instead."""
    from app.ingestion.onprem import import_source

    extra = [s for s in (knowledge_pack(), import_source()) if s]
    primary = _primary_source()
    return MultiSource([primary, *extra]) if extra else primary


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _scope_sig(scope: dict[str, str]) -> bytes:
    """Folded into the file's hash, so a changed label or a changed meaning of a scoped name re-indexes it."""
    if not scope:
        return b""
    from app.ingestion import glossary

    g = glossary.get()
    return ("\0" + "|".join(f"{k}={v}~{g.meaning_of(v)}" for k, v in sorted(scope.items()))).encode()


@dataclass
class IndexStats:
    scanned: int = 0
    indexed: int = 0
    unchanged: int = 0
    removed: int = 0
    failed: int = 0
    protected: int = 0  # missing from this walk but kept: a folder on the way could not be listed
    awaiting: int = 0  # new or changed, waiting for approval (not learned yet)
    queued: int = 0  # of those, newly put in the approval queue by this sync
    rejected: int = 0  # turned down earlier and unchanged since: not learned


def _max_bytes(path: str) -> int:
    if path.lower().endswith(".zip"):  # a Confluence space export carries its attachments
        return get_settings().confluence_export_max_mb * 1024 * 1024
    return MAX_BYTES


async def index_once(session: AsyncSession, source: Source | None = None) -> IndexStats:
    from app.models import DocReview

    if source is None:
        from app import knowledge_sources

        source = await knowledge_sources.build(session)
    stats = IndexStats()
    known = {d.path: d for d in (await session.exec(select(Document))).all() if not d.path.startswith("memory://")}
    reviews = {r.path: r for r in (await session.exec(select(DocReview))).all()}
    seen: set[str] = set()
    if hasattr(source, "aprepare"):
        await source.aprepare()
    try:
        await _walk_and_index(session, source, stats, known, reviews, seen)
    finally:
        if hasattr(source, "close"):
            source.close()
        if hasattr(source, "aclose"):
            await source.aclose()
    for path, rv in reviews.items():  # queue entries for files that are gone (or no longer chosen)
        if path not in seen and not _removal_protected(source, path):
            await session.delete(rv)
    for path, d in known.items():
        if path not in seen:
            from sqlalchemy import delete

            from app.models import DocChunk

            if _removal_protected(source, path):
                stats.protected += 1
                continue
            await session.exec(delete(DocChunk).where(DocChunk.document_id == d.id))  # type: ignore[arg-type]
            await session.delete(d)
            stats.removed += 1
    if stats.protected:
        log.warning("kept %d indexed document(s) the walk could not see: a folder listing failed "
                    "(will be checked again on the next clean walk)", stats.protected)
    await session.commit()
    if stats.queued:
        await get_bus().publish("review.queued", {"count": stats.queued, "waiting": stats.awaiting})
    return stats


def _same_file(row, fi: FileInfo) -> bool:
    return row is not None and row.size_bytes == fi.size and row.mtime is not None and \
        _aware(row.mtime) == _aware(fi.mtime)


async def _hold_for_review(session, source, fi: FileInfo, digest: str, parsed, existing, rv, reviews,
                           stats: IndexStats) -> None:
    """Put a new or changed file in the approval queue (or refresh its entry) instead of learning it."""
    from app.ingestion import confluence
    from app.models import DocReview

    if rv is None:
        rv = DocReview(path=fi.path)
        reviews[fi.path] = rv
    if rv.sha256 != digest or rv.status == "approved":  # new content: back to the queue, decided afresh
        rv.status, rv.decided_by, rv.decided_at, rv.note = "pending", "", None, ""
        rv.first_seen = datetime.now(UTC)
        stats.queued += 1
    src = _owner(source, fi.path)
    rv.source_id = getattr(src, "source_id", None)
    rv.change = "changed" if existing is not None else "new"
    rv.sha256, rv.size_bytes, rv.mtime = digest, fi.size, fi.mtime
    rv.title, rv.doc_type = parsed.title[:300], parsed.doc_type
    rv.sections, rv.pages = len(parsed.sections), confluence.pages_of(parsed.sections)
    is_data = bool(getattr(source, "is_data", lambda _p: False)(fi.path))
    rv.preview = redact(parsed.full_text[:4000], data=is_data)
    session.add(rv)
    await session.commit()
    stats.awaiting += 1


async def _walk_and_index(session, source, stats: IndexStats, known, reviews, seen) -> None:
    for fi in source.walk():
        stats.scanned += 1
        seen.add(fi.path)
        if fi.size > _max_bytes(fi.path):
            continue
        existing = known.get(fi.path)
        review = _needs_review(source, fi.path)
        rv = reviews.get(fi.path)
        try:
            scope = _scope(source, fi.path)
            # cheap pre-check: same size+mtime (and no newer _mamba.yaml / glossary) => skip without reading
            relabelled = bool(scope) and existing is not None and \
                source.scope_mtime(fi.path) > _aware(existing.indexed_at).timestamp()
            if existing and existing.size_bytes == fi.size and existing.mtime == fi.mtime and not relabelled:
                stats.unchanged += 1
                continue
            if review and rv is not None and rv.status in ("pending", "rejected") and _same_file(rv, fi) \
                    and not relabelled:  # still waiting (or turned down) and untouched since: don't re-read it
                if rv.status == "pending":
                    stats.awaiting += 1
                else:
                    stats.rejected += 1
                continue
            data = await source.aread(fi.path) if hasattr(source, "aread") else source.read(fi.path)
            digest = hashlib.sha256(data + _scope_sig(scope)).hexdigest()
            if existing and existing.sha256 == digest:
                existing.mtime, existing.size_bytes = fi.mtime, fi.size
                if relabelled:  # label files changed, this file's label didn't: don't re-hash it every sync
                    existing.indexed_at = datetime.now(UTC)
                session.add(existing)
                await session.commit()
                stats.unchanged += 1
                continue
            parsed = await asyncio.to_thread(_parse_for(source, fi.path), fi.path, data)  # Docling takes a while
            if review and parsed.sections and not (rv is not None and rv.status == "approved"
                                                   and rv.sha256 == digest):
                if rv is not None and rv.status == "rejected" and rv.sha256 == digest:
                    rv.size_bytes, rv.mtime = fi.size, fi.mtime  # touched but the same content: still no
                    session.add(rv)
                    await session.commit()
                    stats.rejected += 1
                    continue
                await _hold_for_review(session, source, fi, digest, parsed, existing, rv, reviews, stats)
                continue
            is_data = bool(getattr(source, "is_data", lambda _p: False)(fi.path))
            for sec in parsed.sections:  # secrets never reach the index; scope travels with every chunk
                sec.text = redact(sec.text, data=is_data)
                if scope:
                    sec.meta = {**scope, **sec.meta}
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
