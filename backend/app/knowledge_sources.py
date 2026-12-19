"""Knowledge sources: the shares, folders and Confluence spaces The Watcher learns from.

Admins manage them on the Sources page (table `knowledgesource`). On the first start of a release with this
table, the .env share (MAMBA_SMB_SERVER / SMB_SHARE / SMB_PATHS) and the import folder are copied in once; after
that the page is the source of truth and those .env settings are ignored. The Mamba-Knowledge pack is always
read and is not listed here.

Kinds:
  smb         a Windows/DFS share, read-only (smbprotocol, files opened "rb"). Folders are browsed and ticked on
              the page; `include` = folders read (none = the whole share), `exclude` = sub-folders skipped.
  folder      a folder mounted read-only into the backend and worker: the import folder ("imports") and any
              extra mounts named in MAMBA_SOURCE_ROOTS ("name=/path,...").
  confluence  a Confluence Server / Data Center, read-only REST (GET only). `include` = space keys.

Approval: with `review` on, a new or changed file waits in the approval queue (DocReview) until someone
approves it; only then is it learned. A file whose old version was approved stays searchable until the new
version is decided.

Logins are never stored in the database: they go to OpenBao at secret/mamba/sites/knowledge-<id> (the only
path the backend may write) and are never returned. Older installs keep working with secret/mamba/smb.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import get_secrets, get_settings

log = logging.getLogger("mamba.sources")

KINDS = ("smb", "folder", "confluence")
SEEDED = "knowledge_sources.seeded"
CRED_KEYS = {"smb": ("username", "password"), "confluence": ("token", "username", "password"), "folder": ()}
LEGACY_SECRET = {"smb": "smb", "confluence": "confluence"}
CHECK_MAX_FILES = 20000
CHECK_MAX_S = 90.0


def secret_name(sid: int) -> str:
    return f"sites/knowledge-{sid}"


# ---------------------------------------------------------------- roots ---- #
def local_roots() -> dict[str, Path]:
    """The folders a `folder` source may read: name -> mounted path."""
    from app.ingestion.smb_watcher import SAMPLE_DOCS

    s = get_settings()
    out: dict[str, Path] = {"imports": Path(s.import_dir)}
    if os.environ.get("MAMBA_LOCAL_DOCS_DIR"):
        out["local"] = Path(os.environ["MAMBA_LOCAL_DOCS_DIR"])
    if s.demo_mode:
        out["samples"] = SAMPLE_DOCS
    for part in (s.source_roots or "").split(","):
        if "=" in part:
            name, path = (x.strip() for x in part.split("=", 1))
            if name and path:
                out[name] = Path(path)
    return out


def clean_rel(rel: str) -> str:
    """A folder path relative to a root: '/'-separated, no '..' (never leaves the root)."""
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise ValueError("folder paths may not contain '..'")
    return "/".join(parts)


# -------------------------------------------------------------- sources ---- #
class FolderSource:
    """A mounted folder, read-only, with the import folder's extras (_mamba.yaml scope, data formats)."""

    def __init__(self, root: Path, include=(), exclude=()):
        from app.ingestion.onprem import ImportSource
        from app.ingestion.smb_watcher import Selection

        self.root = root
        self._inner = ImportSource(root)
        self.selection = Selection(include, exclude, fold=False)

    def walk(self):
        for fi in self._inner.walk():
            rel = Path(fi.path).relative_to(self.root).as_posix()
            if self.selection.selects(rel):
                yield fi

    def read(self, path: str) -> bytes:
        return self._inner.read(path)

    def scope(self, path: str) -> dict[str, str]:
        return self._inner.scope(path)

    def scope_mtime(self, path: str) -> float:
        return self._inner.scope_mtime(path)

    def is_data(self, path: str) -> bool:
        return self._inner.is_data(path)

    def owns(self, path: str) -> bool:
        return path.startswith(str(self.root).rstrip("/") + "/")

    def covers(self, path: str) -> bool:
        """A folder is listed directly; only a missing mount (the whole root gone) proves nothing."""
        try:
            return self.root.is_dir()
        except OSError:
            return False


class ConfluenceSource:
    """The current pages of chosen spaces on a Confluence server. A page is one document; its path is the page's
    link, so citations open it in Confluence. The page's version number stands in for a file size, so an
    edited page (new version) is read again and an unchanged one is not."""

    def __init__(self, base_url: str, spaces: list[str], sec: dict[str, Any], verify: Any = True,
                 transport=None, max_pages: int | None = None, skip_pages: list[str] | tuple = ()):
        self.base = base_url.rstrip("/")
        self.spaces = [s.strip() for s in spaces if s.strip()]
        self.skip_pages = {str(x).strip() for x in skip_pages if str(x).strip()}  # pages forgotten on the page
        self._sec, self._verify, self._transport = sec, verify, transport
        self.max_pages = max_pages or get_settings().confluence_max_pages
        self._client = None
        self._pages: dict[str, Any] = {}
        self.failed: list[str] = []
        self.error = ""

    def _new_client(self):
        from app.connectors.confluence import ConfluenceClient

        return ConfluenceClient(self.base, self._sec, verify=self._verify, transport=self._transport)

    def page_path(self, page_id: str) -> str:
        return f"{self.base}/pages/viewpage.action?pageId={page_id}"

    async def aprepare(self) -> None:
        self._pages, self.failed, self.error = {}, [], ""
        self._client = self._client or self._new_client()
        spaces = self.spaces
        if not spaces:  # no space chosen = every space the account can see
            try:
                spaces = [s["key"] for s in await self._client.spaces()]
            except Exception as exc:
                self.error = _explain(exc)
                self.failed.append("*")
                return
        for key in spaces:
            try:
                async for p in self._client.pages(key, self.max_pages):
                    if p.id in self.skip_pages:
                        continue
                    self._pages[self.page_path(p.id)] = p
                    if len(self._pages) >= self.max_pages:
                        break
            except Exception as exc:
                log.warning("confluence space %s: %s", key, exc)
                self.failed.append(key)
                self.error = _explain(exc)

    def walk(self):
        from app.ingestion.smb_watcher import FileInfo

        for path, p in self._pages.items():
            when = datetime(1970, 1, 1, tzinfo=UTC)
            try:
                if p.when:
                    when = datetime.fromisoformat(p.when.replace("Z", "+00:00"))
            except ValueError:
                pass
            yield FileInfo(path, p.version, when.astimezone(UTC))

    async def aread(self, path: str) -> bytes:
        page_id = path.rsplit("pageId=", 1)[-1]
        self._client = self._client or self._new_client()
        d = await self._client.page(page_id)
        body = ((d.get("body") or {}).get("storage") or {}).get("value", "")
        sp = d.get("space") or {}
        out = {"title": d.get("title", ""), "space": sp.get("name") or sp.get("key", ""),
               "version": (d.get("version") or {}).get("number"), "when": (d.get("version") or {}).get("when", ""),
               "ancestors": [a.get("title", "") for a in d.get("ancestors") or []], "storage": body}
        return json.dumps(out, ensure_ascii=False).encode()

    def read(self, path: str) -> bytes:  # the sync API is not used for Confluence
        raise RuntimeError("Confluence pages are read with aread()")

    @staticmethod
    def parse(path: str, data: bytes):
        from app.ingestion.confluence import storage_sections
        from app.ingestion.parsers import ParsedDoc, Section

        d = json.loads(data)
        title = d.get("title") or "Confluence page"
        base = {"source": "confluence", "page": title, "url": path}
        if d.get("space"):
            base["space"] = d["space"]
        if d.get("when"):
            base["updated"] = str(d["when"])[:10]
        top = [*d.get("ancestors", [])[-2:], title]  # the parent pages give a short page its context
        sections = storage_sections(" > ".join(top), d.get("storage", ""), base)
        return ParsedDoc("confluence", title, sections or [Section("")])

    def owns(self, path: str) -> bool:
        return path.startswith(self.base + "/pages/viewpage.action?pageId=")

    def covers(self, path: str) -> bool:
        if path.rsplit("pageId=", 1)[-1] in self.skip_pages:
            return True
        return not self.failed  # a space that failed to list proves nothing about its pages

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


class BrokenSource:
    """A source that could not start (no login yet, server unreachable): reads nothing and keeps everything it
    had learned until it works again."""

    def __init__(self, prefix: str, error: str, fold: bool):
        self.prefix, self.error, self.fold = prefix, error, fold

    def walk(self) -> Iterator:
        return iter(())

    def read(self, path: str) -> bytes:  # pragma: no cover - never walked
        raise RuntimeError(self.error)

    def owns(self, path: str) -> bool:
        return (path.casefold() if self.fold else path).startswith(self.prefix)

    def covers(self, path: str) -> bool:
        return False


def prefix(row) -> tuple[str, bool]:
    """(path prefix of everything this source learns, case-insensitive?)"""
    if row.kind == "smb":
        return ("\\\\" + row.server + "\\" + row.share + "\\").casefold(), True
    if row.kind == "folder":
        root = local_roots().get(row.share)
        return (str(root).rstrip("/") + "/" if root else f"/nonexistent/{row.share}/"), False
    return row.server.rstrip("/") + "/pages/viewpage.action?pageId=", False


def owns(row, path: str) -> bool:
    p, fold = prefix(row)
    return (path.casefold() if fold else path).startswith(p)


# ---------------------------------------------------------- credentials ---- #
def credentials(row) -> tuple[dict[str, Any], str]:
    """(login, where it came from). The page's own login first, then the older bao-put.sh path."""
    sec = get_secrets()
    try:
        own = sec.read(secret_name(row.id)) if row.id else {}
    except Exception:
        own = {}
    if own and any(own.get(k) for k in CRED_KEYS.get(row.kind, ())):
        return dict(own), "page"
    legacy = LEGACY_SECRET.get(row.kind)
    if legacy:
        try:
            old = sec.read(legacy)
        except Exception:
            old = {}
        if old:
            return dict(old), legacy
    return {}, ""


async def warm_secrets(rows) -> None:
    """Read the logins these sources use into the cache off the event loop (Sources page lists)."""
    sec = get_secrets()
    if get_settings().demo_mode or not sec.available:
        return
    paths = [secret_name(r.id) for r in rows if r.id and r.kind != "folder"]
    paths += [LEGACY_SECRET[r.kind] for r in rows if LEGACY_SECRET.get(r.kind)]
    await sec.warm(paths)


def credential_status(row) -> dict[str, Any]:
    if row.kind == "folder":
        return {"needed": False}
    try:
        sec, where = credentials(row)
    except Exception:
        sec, where = {}, ""
    kind = "token" if sec.get("token") else ("password" if sec.get("password") else "")
    return {"needed": True, "set": bool(kind), "kind": kind, "username": str(sec.get("username") or ""),
            "from": where}


def write_credentials(row, data: dict[str, Any]) -> None:
    keys = CRED_KEYS.get(row.kind, ())
    clean = {k: str(data.get(k) or "").strip() for k in keys}
    if row.kind == "smb" and not (clean["username"] and clean["password"]):
        raise ValueError("a share login needs a username (DOMAIN\\user or user@domain) and a password")
    if row.kind == "confluence" and not (clean.get("token") or (clean.get("username") and clean.get("password"))):
        raise ValueError("a Confluence login needs a personal access token, or a username and password")
    get_secrets().write(secret_name(row.id), clean)


def clear_credentials(sid: int) -> None:
    get_secrets().write(secret_name(sid), {"cleared": "true"})


# ----------------------------------------------------------- build one ---- #
def _verify(row):
    from app import sites

    cfg = sites.SiteCfg("confluence", row.name, row.server, tls_mode=(row.options or {}).get("tls_mode", "ca"),
                        tls_cert_pem=row.tls_cert_pem or "")
    return sites.verify(cfg)


def make_source(row, transport=None):
    """The live source for one row. Raises when it cannot start (no login, server unreachable)."""
    from app.ingestion.smb_watcher import SmbSource

    opts = row.options or {}
    if row.kind == "folder":
        root = local_roots().get(row.share)
        if root is None:
            raise ValueError(f"folder '{row.share}' is not mounted on this server")
        src: Any = FolderSource(root, row.include or [], row.exclude or [])
    elif row.kind == "smb":
        sec, _ = credentials(row)
        if not sec.get("username") or not sec.get("password"):
            raise ValueError("no login set for this share yet")
        src = SmbSource(row.server, row.share, list(row.include or []), sec["username"], sec["password"],
                        exclude=list(row.exclude or []), port=int(opts.get("port") or 445))
    elif row.kind == "confluence":
        sec, _ = credentials(row)
        src = ConfluenceSource(row.server, list(row.include or []), sec, verify=_verify(row),
                               transport=transport or _test_transport(), skip_pages=list(row.exclude or []))
    else:
        raise ValueError(f"unknown source kind {row.kind}")
    src.source_id, src.review, src.label = row.id, bool(row.review), row.name
    return src


_transport_override = None


def _test_transport():
    """Tests and the simulator inject an httpx transport for Confluence here."""
    return _transport_override


def set_test_transport(t) -> None:
    global _transport_override
    _transport_override = t


# ------------------------------------------------------------ the table ---- #
async def load_rows(session):
    """Every source row, or None before the one-time seed (then .env is used)."""
    from sqlmodel import select

    from app.models import AuditLog, KnowledgeSource

    rows = (await session.exec(select(KnowledgeSource).order_by(KnowledgeSource.id))).all()  # type: ignore[arg-type]
    if rows:
        return list(rows)
    seeded = (await session.exec(select(AuditLog.id).where(AuditLog.action == SEEDED).limit(1))).first()
    return [] if seeded else None


async def build(session):
    """What the sync walks: every enabled source, then the knowledge pack."""
    from app.ingestion.smb_watcher import MultiSource, default_source, knowledge_pack

    rows = await load_rows(session)
    if rows is None:
        return await asyncio.to_thread(default_source)
    srcs: list[Any] = []
    for row in rows:
        if not row.enabled:
            continue
        try:
            src = await asyncio.to_thread(make_source, row)
        except Exception as exc:
            p, fold = prefix(row)
            log.warning("source %s not read this time: %s", row.name, _explain(exc))
            src = BrokenSource(p, _explain(exc), fold)
            src.source_id, src.review, src.label = row.id, bool(row.review), row.name
        srcs.append(src)
    pack = knowledge_pack()
    if pack:
        srcs.append(pack)
    return MultiSource(srcs)


def env_rows() -> list[dict[str, Any]]:
    s = get_settings()
    review = bool(s.sources_review_default)
    rows: list[dict[str, Any]] = []
    if os.environ.get("MAMBA_LOCAL_DOCS_DIR"):
        rows.append({"name": "Local documents", "kind": "folder", "share": "local", "review": False})  # dev, simulator
    elif s.demo_mode:
        rows.append({"name": "Sample documents", "kind": "folder", "share": "samples", "review": False})
    elif s.smb_server:  # empty = no share configured (H5: no placeholder host)
        rows.append({"name": "Team share", "kind": "smb", "server": s.smb_server, "share": s.smb_share,
                     "include": s.smb_path_list, "review": review})
    rows.append({"name": "Import folder", "kind": "folder", "share": "imports", "review": review})
    return rows


async def seed_from_env(session=None) -> int:
    from sqlmodel import select

    from app.db import session_scope
    from app.models import AuditLog, KnowledgeSource

    async def run(sess) -> int:
        if (await sess.exec(select(KnowledgeSource.id).limit(1))).first() is not None:
            return 0
        if (await sess.exec(select(AuditLog.id).where(AuditLog.action == SEEDED).limit(1))).first() is not None:
            return 0
        rows = env_rows()
        for r in rows:
            sess.add(KnowledgeSource(**r, source="env", created_by="install", updated_by="install"))
        sess.add(AuditLog(actor="system", action=SEEDED, target="knowledge_sources",
                          detail={"sources": [r["name"] for r in rows]}))
        await sess.commit()
        log.info("sources: copied %d source(s) from .env into the Sources page", len(rows))
        return len(rows)

    try:
        if session is not None:
            return await run(session)
        async with session_scope() as sess:
            return await run(sess)
    except Exception as exc:  # two processes seeding at once: the unique name stops the second
        log.info("sources: seed skipped (%s)", exc)
        return 0


# ------------------------------------------------------- browse / check ---- #
def _explain(exc: BaseException) -> str:
    from app import sites

    try:
        return sites._explain(exc)
    except Exception:
        return f"{type(exc).__name__}: {exc}"[:300]


def _supported(name: str, kind: str) -> bool:
    from app.ingestion.onprem import FORMATS
    from app.ingestion.parsers import SUPPORTED

    ext = os.path.splitext(name)[1].lower()
    return ext in (FORMATS if kind == "folder" else SUPPORTED)


def browse_sync(row, rel: str = "") -> dict[str, Any]:
    """One folder's sub-folders (and how many readable files sit directly in it), for the folder picker."""
    rel = clean_rel(rel)
    folders: list[dict[str, Any]] = []
    files = other = 0
    if row.kind == "folder":
        root = local_roots().get(row.share)
        if root is None or not root.is_dir():
            raise ValueError(f"folder '{row.share}' is not mounted on this server")
        d = (root / rel) if rel else root
        if not d.is_dir():
            raise ValueError(f"no folder {rel or '/'} here")
        for p in sorted(d.iterdir(), key=lambda x: x.name.casefold()):
            if p.name.startswith((".", "~$")):
                continue
            if p.is_dir():
                folders.append({"name": p.name, "path": f"{rel}/{p.name}".strip("/")})
            elif _supported(p.name, "folder"):
                files += 1
            else:
                other += 1
    elif row.kind == "smb":
        src = make_source(row)
        try:
            entries = src.listdir(rel)
        finally:
            src.close()
        for e in sorted(entries, key=lambda x: x.name.casefold()):
            if e.name.startswith((".", "~$")) or e.name in (".", ".."):
                continue
            if e.is_dir():
                folders.append({"name": e.name, "path": f"{rel}/{e.name}".strip("/")})
            elif _supported(e.name, "smb"):
                files += 1
            else:
                other += 1
    else:
        raise ValueError("Confluence sources list spaces, not folders")
    return {"path": rel, "folders": folders, "files": files, "other_files": other}


async def browse(row, rel: str = "") -> dict[str, Any]:
    if row.kind == "confluence":
        from app.connectors.confluence import ConfluenceClient

        sec, _ = credentials(row)
        async with ConfluenceClient(row.server, sec, verify=_verify(row), transport=_test_transport()) as c:
            spaces = await c.spaces()
        return {"path": "", "spaces": spaces, "folders": [], "files": 0, "other_files": 0}
    return await asyncio.to_thread(browse_sync, row, rel)


async def check(row) -> dict[str, Any]:
    """Walk what is chosen (nothing is learned): how many files, where, which types. Counts and folder names
    only; no file content. Stops after CHECK_MAX_FILES files or CHECK_MAX_S seconds."""
    t0 = time.monotonic()
    by_folder: Counter = Counter()
    by_type: Counter = Counter()
    sample: list[str] = []
    n = 0
    truncated = False
    src = await asyncio.to_thread(make_source, row)
    try:
        if hasattr(src, "aprepare"):
            await src.aprepare()

        def walk() -> tuple[int, bool]:
            count, cut = 0, False
            for fi in src.walk():
                rel = _rel(row, src, fi.path)
                top = "/".join(rel.split("/")[:-1][:2]) or "/"
                by_folder[top] += 1
                by_type[os.path.splitext(rel)[1].lower() or ("page" if row.kind == "confluence" else "(none)")] += 1
                if len(sample) < 12:
                    sample.append(rel)
                count += 1
                if count >= CHECK_MAX_FILES or time.monotonic() - t0 > CHECK_MAX_S:
                    cut = True
                    break
            return count, cut

        n, truncated = await asyncio.to_thread(walk)
    finally:
        if hasattr(src, "close"):
            src.close()
        if hasattr(src, "aclose"):
            await src.aclose()
    failed = len(getattr(src, "failed", ()) or ())
    status = "fail" if failed and not n else ("warn" if failed or not n else "ok")
    return {"ok": status != "fail", "status": status, "files": n, "truncated": truncated,
            "by_folder": [{"folder": k, "files": v} for k, v in by_folder.most_common(40)],
            "by_type": dict(by_type.most_common(12)), "sample": sample, "unreadable_folders": failed,
            "error": getattr(src, "error", ""), "seconds": round(time.monotonic() - t0, 1),
            "at": datetime.now(UTC).isoformat()}


def _rel(row, src, path: str) -> str:
    if row.kind == "smb":
        return src.rel(path).replace("\\", "/")
    if row.kind == "folder":
        return Path(path).relative_to(src.root).as_posix()
    p = src._pages.get(path)
    return f"{p.space}/{p.title}" if p else path
