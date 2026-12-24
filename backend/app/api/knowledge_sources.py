"""Sources page: what The Watcher reads, and the approval queue for what it learns.

Everyone signed in sees the sources (names, where, chosen folders, counts). Admins add, edit, disable and
delete sources, browse a share or folder and tick the folders to read, set logins (straight to OpenBao, never
returned), run a check (counts only, nothing learned) and start a sync.

Approval queue: engineers and admins see what is waiting (title, type, where, a preview with secrets blanked);
admins approve or reject. Approved material is learned by the next sync, which is started at once.
Every change and decision is in the audit log. Sources are only ever read.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app import knowledge_sources as ks
from app.auth.ad_ldap import Principal, current_user, require_admin, require_engineer
from app.db import get_session
from app.events import audit, get_bus
from app.models import DocReview, Document, KnowledgeSource, WatcherJob

router = APIRouter(prefix="/api", tags=["sources"])

NAME_RE = re.compile(r"^[^\x00-\x1f]{1,60}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
SHARE_RE = re.compile(r"^[^\\/:*?\"<>|\x00-\x1f]{1,80}$")
SPACE_RE = re.compile(r"^[A-Za-z0-9_~-]{1,255}$")
MAX_FOLDERS = 200
MAX_SKIPPED = 2000  # forgetting adds entries here, file by file if need be, so it is roomier than the chosen folders


class SourceIn(BaseModel):
    name: str
    kind: str
    enabled: bool = True
    review: bool = True
    server: str = ""
    share: str = ""
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    options: dict[str, str] = Field(default_factory=dict)
    tls_cert_pem: str = ""
    note: str = ""


class SourcePatch(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    review: bool | None = None
    server: str | None = None
    share: str | None = None
    include: list[str] | None = None
    exclude: list[str] | None = None
    options: dict[str, str] | None = None
    tls_cert_pem: str | None = None
    note: str | None = None


class LoginIn(BaseModel):
    username: str = ""
    password: str = ""
    token: str = ""


class BrowseIn(BaseModel):
    path: str = ""


class ForgetIn(BaseModel):
    # files or folders, relative to the source root as the page shows them ('/'-separated); Confluence: page ids
    items: list[str] = Field(default_factory=list)
    note: str = ""


class DecideIn(BaseModel):
    ids: list[int] = Field(default_factory=list)
    decision: str  # approve | reject
    note: str = ""
    # instead of ids: everything waiting from one source (optionally under one folder)
    source_id: int | None = None
    folder: str = ""


def _iso(d):
    return d.isoformat() if d else None


def _validate(kind: str, name: str, server: str, share: str, include: list[str], exclude: list[str],
              options: dict[str, str], pem: str) -> tuple[str, str, list[str], list[str], dict[str, str]]:
    if kind not in ks.KINDS:
        raise HTTPException(422, f"kind must be one of {', '.join(ks.KINDS)}")
    if not NAME_RE.match(name) or not name.strip():
        raise HTTPException(422, "name: 1-60 characters")
    server, share = server.strip(), share.strip().strip("\\/")
    opts: dict[str, str] = {}
    if kind == "smb":
        server = server.strip("\\/")
        if not HOST_RE.match(server):
            raise HTTPException(422, "server: the file server or DFS namespace host name, e.g. fileserver.corp.local")
        if not SHARE_RE.match(share):
            raise HTTPException(422, "share: the share name only, e.g. NetEng (pick folders inside it below)")
        port = str(options.get("port") or "").strip()
        if port:
            if not port.isdigit() or not 0 < int(port) < 65536:
                raise HTTPException(422, "port must be a number (445 normally)")
            if int(port) != 445:
                opts["port"] = port
    elif kind == "folder":
        if share not in ks.local_roots():
            raise HTTPException(422, f"folder must be one of the mounted folders: {', '.join(ks.local_roots())}")
        server = ""
    else:
        from app import sites

        server = server.rstrip("/")
        try:
            sites._host_port(server)
        except ValueError:
            raise HTTPException(422, "Confluence address must be https://host[:port][/context]") from None
        share = ""
        mode = (options.get("tls_mode") or "ca").strip()
        if mode not in sites.TLS_MODES:
            raise HTTPException(422, f"tls_mode must be one of {', '.join(sites.TLS_MODES)}")
        if mode == "pin":
            if not pem.strip():
                raise HTTPException(422, "pin needs the server certificate: use 'Fetch certificate' first")
            try:
                sites.cert_info(pem)
            except Exception:
                raise HTTPException(422, "the pinned certificate is not a valid PEM certificate") from None
        opts["tls_mode"] = mode
    try:
        if kind == "confluence":
            bad = [x for x in include if not SPACE_RE.match(x.strip())]
            if bad:
                raise HTTPException(422, f"not a space key: {bad[0]}")
            if any(not x.strip().isdigit() for x in exclude if x.strip()):
                raise HTTPException(422, "skipped Confluence pages are page ids")
            inc = sorted({x.strip() for x in include if x.strip()})
            exc = sorted({x.strip() for x in exclude if x.strip()})
        else:
            inc = sorted({ks.clean_rel(x) for x in include} - {""})
            exc = sorted({ks.clean_rel(x) for x in exclude} - {""})
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    if len(inc) > MAX_FOLDERS:
        raise HTTPException(422, f"at most {MAX_FOLDERS} folders: choose parent folders instead")
    if len(exc) > MAX_SKIPPED:
        raise HTTPException(422, f"at most {MAX_SKIPPED} skipped entries: skip parent folders instead")
    return server, share, inc, exc, opts


async def _counts(session: AsyncSession, rows: list[KnowledgeSource]) -> dict[int, dict]:
    """Indexed documents and waiting items per source (paths matched by each source's prefix)."""
    out = {r.id: {"documents": 0, "chunks": 0, "failed": 0, "waiting": 0, "rejected": 0} for r in rows}
    docs = (await session.exec(select(Document.path, Document.chunk_count, Document.error))).all()
    for path, chunks, err in docs:
        for r in rows:
            if ks.owns(r, path):
                c = out[r.id]
                c["documents"] += 1
                c["chunks"] += chunks or 0
                c["failed"] += 1 if err else 0
                break
    q = select(DocReview.source_id, DocReview.status, func.count()).group_by(DocReview.source_id, DocReview.status)
    for sid, status, n in (await session.exec(q)).all():
        if sid in out and status == "pending":
            out[sid]["waiting"] = n
        elif sid in out and status == "rejected":
            out[sid]["rejected"] = n
    return out


def _view(r: KnowledgeSource, admin: bool, counts: dict | None = None) -> dict:
    out = {"id": r.id, "name": r.name, "kind": r.kind, "enabled": r.enabled, "review": r.review,
           "server": r.server, "share": r.share, "include": r.include or [], "exclude": r.exclude or [],
           "options": r.options or {}, "note": r.note, "source": r.source, "where": where(r),
           "last_check": r.last_check or None, "counts": counts or {}, "credentials": None, "cert": None,
           "created_by": r.created_by, "created_at": _iso(r.created_at), "updated_by": r.updated_by,
           "updated_at": _iso(r.updated_at)}
    if r.tls_cert_pem:
        from app import sites

        try:
            out["cert"] = sites.cert_info(r.tls_cert_pem)
        except Exception:
            out["cert"] = {"error": "saved certificate unreadable"}
    if admin:
        out["credentials"] = ks.credential_status(r) if not _demo() or r.kind == "folder" else {
            "needed": True, "set": False, "kind": "", "username": "", "from": ""}
    return out


def where(r: KnowledgeSource) -> str:
    if r.kind == "smb":
        return f"\\\\{r.server}\\{r.share}"
    if r.kind == "folder":
        root = ks.local_roots().get(r.share)
        return f"{r.share} ({root})" if root else f"{r.share} (not mounted)"
    return r.server


def _demo() -> bool:
    from app.config import get_settings

    return get_settings().demo_mode


async def _get(session: AsyncSession, sid: int) -> KnowledgeSource:
    r = await session.get(KnowledgeSource, sid)
    if r is None:
        raise HTTPException(404, "no such source")
    return r


async def _taken(session: AsyncSession, name: str, not_id: int | None = None) -> bool:
    rows = (await session.exec(select(KnowledgeSource))).all()
    return any(x.name.casefold() == name.casefold() and x.id != not_id for x in rows)


async def queue_sync(bg: BackgroundTasks, by: str) -> str:
    """Start the document sync now: on the worker if it is up, else inside the API."""
    from app.api.routes import _worker_state
    from app.jobs import run_job

    state = await _worker_state()
    if state["worker"] == "up":
        r = await get_bus()._r()
        await r.rpush("mamba:commands", json.dumps({"run": "smb_index", "by": by}))
        return "worker"
    bg.add_task(run_job, "smb_index", force=True, trigger="run_now", by=by)
    return "api"


# ----------------------------------------------------------------- sources -- #
@router.get("/sources")
async def list_sources(user: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    from app.ingestion.smb_watcher import knowledge_pack

    await ks.seed_from_env(session)
    rows = list((await session.exec(select(KnowledgeSource).order_by(KnowledgeSource.id))).all())  # type: ignore
    counts = await _counts(session, rows)
    waiting = (await session.exec(select(func.count()).select_from(DocReview)
                                  .where(DocReview.status == "pending"))).one()
    job = await session.get(WatcherJob, "smb_index")
    pack = knowledge_pack()
    if user.is_admin:
        await ks.warm_secrets(rows)
    return {"sources": [_view(r, user.is_admin, counts.get(r.id)) for r in rows], "can_edit": user.is_admin,
            "can_review": user.at_least_engineer, "waiting": waiting, "kinds": list(ks.KINDS),
            "roots": [{"name": k, "path": str(v), "mounted": v.is_dir()} for k, v in ks.local_roots().items()],
            "pack": {"present": pack is not None, "path": str(pack.root) if pack else ""},
            "sync": {"last_run": _iso(job.last_run) if job else None, "last_status": job.last_status if job else "",
                     "enabled": job.enabled if job else True} if job else None,
            "demo": _demo()}


@router.post("/sources")
async def create_source(body: SourceIn, admin: Principal = Depends(require_admin),
                        session: AsyncSession = Depends(get_session)):
    name = body.name.strip()
    server, share, inc, exc, opts = _validate(body.kind, name, body.server, body.share, body.include, body.exclude,
                                              body.options, body.tls_cert_pem)
    if await _taken(session, name):
        raise HTTPException(409, f"there is already a source named {name}")
    await ks.seed_from_env(session)  # so the .env sources are not seeded on top of a page-made one later
    r = KnowledgeSource(name=name, kind=body.kind, enabled=body.enabled, review=body.review, server=server,
                        share=share, include=inc, exclude=exc, options=opts,
                        tls_cert_pem=body.tls_cert_pem.strip() + "\n" if opts.get("tls_mode") == "pin" else "",
                        note=body.note.strip()[:300], source="page", created_by=admin.username,
                        updated_by=admin.username)
    session.add(r)
    await session.commit()
    await session.refresh(r)
    await audit(session, admin.username, "source.added", r.name, kind=r.kind, where=where(r), include=inc,
                exclude=exc, review=r.review)
    return _view(r, True)


@router.patch("/sources/{sid}")
async def update_source(sid: int, body: SourcePatch, admin: Principal = Depends(require_admin),
                        session: AsyncSession = Depends(get_session)):
    r = await _get(session, sid)
    name = body.name.strip() if body.name is not None else r.name
    pem = body.tls_cert_pem if body.tls_cert_pem is not None else (r.tls_cert_pem or "")
    server, share, inc, exc, opts = _validate(
        r.kind, name, body.server if body.server is not None else r.server,
        body.share if body.share is not None else r.share,
        body.include if body.include is not None else (r.include or []),
        body.exclude if body.exclude is not None else (r.exclude or []),
        body.options if body.options is not None else {k: str(v) for k, v in (r.options or {}).items()}, pem)
    changed: dict = {}
    if name != r.name:
        if await _taken(session, name, r.id):
            raise HTTPException(409, f"there is already a source named {name}")
        changed["name"] = [r.name, name]
        r.name = name
    for field, new in (("server", server), ("share", share), ("include", inc), ("exclude", exc),
                       ("options", opts)):
        old = getattr(r, field)
        if (old or ([] if field in ("include", "exclude") else ({} if field == "options" else ""))) != new:
            changed[field] = [old, new]
            setattr(r, field, new)
    new_pem = pem.strip() + "\n" if opts.get("tls_mode") == "pin" and pem.strip() else ""
    if new_pem != (r.tls_cert_pem or ""):
        changed["certificate"] = "changed" if new_pem else "removed"
        r.tls_cert_pem = new_pem
    for field in ("enabled", "review"):
        v = getattr(body, field)
        if v is not None and v != getattr(r, field):
            changed[field] = v
            setattr(r, field, v)
    if body.note is not None and body.note.strip()[:300] != r.note:
        r.note = body.note.strip()[:300]
        changed["note"] = True
    if changed:
        r.updated_by, r.updated_at = admin.username, datetime.now(UTC)
        if {"server", "share", "include", "exclude", "options", "certificate"} & changed.keys():
            r.last_check = {}  # an old check describes a different choice
        session.add(r)
        await session.commit()
        await session.refresh(r)
        await audit(session, admin.username, "source.changed", r.name, **changed)
    counts = await _counts(session, [r])
    return _view(r, True, counts.get(r.id))


@router.delete("/sources/{sid}")
async def delete_source(sid: int, admin: Principal = Depends(require_admin),
                        session: AsyncSession = Depends(get_session)):
    r = await _get(session, sid)
    label = r.name
    await session.delete(r)
    for rv in (await session.exec(select(DocReview).where(DocReview.source_id == sid))).all():
        await session.delete(rv)
    await session.commit()
    cleared = False
    if not _demo() and r.kind != "folder":
        try:
            await asyncio.to_thread(ks.clear_credentials, sid)
            cleared = True
        except Exception:
            pass
    await audit(session, admin.username, "source.removed", label, login_cleared=cleared)
    return {"ok": True, "note": "what was learned from it is forgotten at the next sync"}


@router.put("/sources/{sid}/credentials")
async def set_login(sid: int, body: LoginIn, admin: Principal = Depends(require_admin),
                    session: AsyncSession = Depends(get_session)):
    r = await _get(session, sid)
    if r.kind == "folder":
        raise HTTPException(409, "a mounted folder needs no login")
    if _demo():
        raise HTTPException(409, "demo mode has no OpenBao logins to set")
    try:
        await asyncio.to_thread(ks.write_credentials, r, body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except Exception as exc:
        raise HTTPException(502, f"OpenBao refused the write: {type(exc).__name__}") from None
    r.last_check = {}
    session.add(r)
    await session.commit()
    await audit(session, admin.username, "source.login.set", r.name, username=body.username.strip(),
                token=bool(body.token.strip()))
    await ks.warm_secrets([r])
    return ks.credential_status(r)


@router.post("/sources/{sid}/browse")
async def browse_source(sid: int, body: BrowseIn, _: Principal = Depends(require_admin),
                        session: AsyncSession = Depends(get_session)):
    r = await _get(session, sid)
    try:
        return await ks.browse(r, body.path)
    except Exception as exc:
        raise HTTPException(502, f"could not list {body.path or 'the top'}: {ks._explain(exc)}") from None


@router.post("/sources/{sid}/check")
async def check_source(sid: int, admin: Principal = Depends(require_admin),
                       session: AsyncSession = Depends(get_session)):
    r = await _get(session, sid)
    try:
        res = await ks.check(r)
    except Exception as exc:
        res = {"ok": False, "status": "fail", "files": 0, "error": ks._explain(exc), "by_folder": [],
               "by_type": {}, "sample": [], "at": datetime.now(UTC).isoformat()}
    r.last_check = {k: res.get(k) for k in ("ok", "status", "files", "truncated", "by_folder", "by_type", "error",
                                            "unreadable_folders", "at")}
    session.add(r)
    await session.commit()
    await audit(session, admin.username, "source.checked", r.name, status=res["status"], files=res.get("files"))
    return res


@router.post("/sources/sync")
async def sync_now(bg: BackgroundTasks, admin: Principal = Depends(require_admin),
                   session: AsyncSession = Depends(get_session)):
    runs_in = await queue_sync(bg, admin.username)
    await audit(session, admin.username, "watcher.run", "smb_index", where=runs_in)
    return {"queued": "smb_index", "runs_in": runs_in}


def _rel_of(r: KnowledgeSource, path: str) -> str:
    p, _ = ks.prefix(r)
    if r.kind == "confluence":
        return path.rsplit("pageId=", 1)[-1]
    return path[len(p):].replace("\\", "/") if len(path) >= len(p) else path


def _norm(r: KnowledgeSource, rel: str) -> str:
    return rel.casefold() if r.kind == "smb" else rel  # Windows shares compare names without case


def _covered(rel: str, entries: set[str]) -> bool:
    """True when `rel` is one of the entries or lies under one of them."""
    return rel in entries or any(rel[:i] in entries for i, ch in enumerate(rel) if ch == "/")


def _outermost(r: KnowledgeSource, entries: list[str]) -> list[str]:
    """The entries without duplicates and without anything a listed parent folder already covers."""
    by_key = {_norm(r, e): e for e in entries}
    keys = set(by_key)
    return sorted(e for k, e in by_key.items() if "/" not in k or not _covered(k.rsplit("/", 1)[0], keys))


@router.post("/sources/{sid}/forget")
async def forget(sid: int, body: ForgetIn, admin: Principal = Depends(require_admin),
                 session: AsyncSession = Depends(get_session)):
    """Forget files or whole folders already learned from this source, and keep them out from now on: they are
    added to the source's skipped list (Confluence: skipped pages), their passages are deleted at once, and any
    queue entries for them are dropped. Undo by removing the entry from the skipped list (Edit)."""
    from sqlalchemy import delete

    from app.models import DocChunk

    r = await _get(session, sid)
    try:
        items = sorted({x.strip() if r.kind == "confluence" else ks.clean_rel(x) for x in body.items} - {""})
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    if not items:
        raise HTTPException(422, "nothing to forget")
    if r.kind == "confluence" and any(not x.isdigit() for x in items):
        raise HTTPException(422, "Confluence pages are forgotten by page id")
    # a skipped parent folder covers everything under it: keep the list short instead of piling up entries
    merged = _outermost(r, [*(r.exclude or []), *items])
    if len(merged) > MAX_SKIPPED:
        raise HTTPException(422, f"at most {MAX_SKIPPED} skipped entries: forget a parent folder instead")
    wanted = {_norm(r, i) for i in items}

    def hit(path: str) -> bool:
        return _covered(_norm(r, _rel_of(r, path)), wanted)

    docs = (await session.exec(select(Document.id, Document.path))).all()
    ids = [i for i, path in docs if ks.owns(r, path) and hit(path)]
    for n in range(0, len(ids), 500):  # a whole share can be thousands of documents
        part = ids[n:n + 500]
        await session.exec(delete(DocChunk).where(DocChunk.document_id.in_(part)))  # type: ignore[attr-defined]
        await session.exec(delete(Document).where(Document.id.in_(part)))  # type: ignore[union-attr]
    queued = [q for q in (await session.exec(select(DocReview).where(DocReview.source_id == sid))).all()
              if hit(q.path)]
    for q in queued:
        await session.delete(q)
    r.exclude = merged
    r.updated_by, r.updated_at = admin.username, datetime.now(UTC)
    session.add(r)
    await session.commit()
    await audit(session, admin.username, "source.forgot", r.name, items=items[:50], documents=len(ids),
                note=body.note.strip()[:300])
    await get_bus().publish("doc.forgotten", {"source": r.name, "count": len(ids)})
    return {"forgotten": len(ids), "dropped_from_queue": len(queued), "skipped": items}


@router.get("/sources/{sid}/learned")
async def learned_folder(sid: int, path: str = "", q: str = "", limit: int = 500,
                         _: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    """One level of what was learned from this source, for the folder tree: the sub-folders of `path` with the
    number of learned documents anywhere under each, and the documents directly in it. With `q`, every folder at
    any depth whose name matches, and every document whose name or title matches. Read from the index, so it shows
    what is remembered even if the share is unreachable or the file is gone."""
    r = await _get(session, sid)
    try:
        at = ks.clean_rel(path)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    base, needle = _norm(r, at) + "/" if at else "", q.strip().casefold()
    limit = max(1, min(limit, 1000))
    cols = select(Document.id, Document.path, Document.title, Document.indexed_at, Document.error)
    folders: dict[str, dict] = {}
    files = []
    total = 0
    for did, dpath, title, indexed_at, error in (await session.exec(cols)).all():
        if not ks.owns(r, dpath):
            continue
        rel = _rel_of(r, dpath)
        if needle:
            parts = rel.split("/") if r.kind != "confluence" else [rel]
            hits = ["/".join(parts[:n]) for n in range(1, len(parts)) if needle in parts[n - 1].casefold()]
            direct = needle in parts[-1].casefold() or needle in (title or "").casefold()
        elif _norm(r, rel).startswith(base):
            rest = rel[len(base):]
            hits = [rel[:len(base)] + rest.split("/", 1)[0]] if "/" in rest else []
            direct = not hits
        else:
            continue
        total += 1 if hits or direct else 0
        for f in hits:
            row = folders.setdefault(_norm(r, f), {"name": f.rsplit("/", 1)[-1], "path": f, "documents": 0})
            row["documents"] += 1
        if direct:
            files.append({"id": did, "rel": rel, "title": title, "indexed_at": _iso(indexed_at), "error": error})
    files.sort(key=lambda d: (d["rel"] if r.kind != "confluence" else d["title"] or "").casefold())
    found = sorted(folders.values(), key=lambda f: f["path"].casefold())
    return {"path": at, "total": total, "folders": found[:limit], "more_folders": max(0, len(found) - limit),
            "files": files[:limit], "more_files": max(0, len(files) - limit)}


@router.get("/sources/{sid}/documents")
async def source_documents(sid: int, limit: int = 300, q: str = "", _: Principal = Depends(current_user),
                           session: AsyncSession = Depends(get_session)):
    """What has been learned from this source: folders with counts, and the most recent (or matching) documents."""
    r = await _get(session, sid)
    p, fold = ks.prefix(r)
    docs = [d for d in (await session.exec(select(Document).order_by(Document.indexed_at.desc()))).all()  # type: ignore
            if ks.owns(r, d.path)]
    folders: dict[str, int] = {}
    out = []
    needle = q.strip().casefold()
    for d in docs:
        rel = _rel_of(r, d.path)
        folder = "/".join(rel.split("/")[:-1][:2]) or "/"
        folders[folder] = folders.get(folder, 0) + 1
        if needle and needle not in rel.casefold() and needle not in (d.title or "").casefold():
            continue
        if len(out) < max(1, min(limit, 1000)):
            out.append({"id": d.id, "rel": rel, "title": d.title,
                        "doc_type": d.doc_type, "chunks": d.chunk_count, "indexed_at": _iso(d.indexed_at),
                        "error": d.error})
    return {"total": len(docs), "folders": sorted(({"folder": k, "documents": v} for k, v in folders.items()),
                                                  key=lambda x: (-x["documents"], x["folder"])),
            "documents": out}


# ------------------------------------------------------------------ review -- #
def _review_view(rv: DocReview, src: KnowledgeSource | None, full: bool = False) -> dict:
    rel = rv.path
    if src is not None:
        p, _ = ks.prefix(src)
        if ks.owns(src, rv.path):
            rel = rv.path[len(p):].replace("\\", "/")
    out = {"id": rv.id, "path": rv.path, "rel": rel if not (src and src.kind == "confluence") else rv.title,
           "source_id": rv.source_id, "source": src.name if src else "", "source_kind": src.kind if src else "",
           "status": rv.status, "change": rv.change, "title": rv.title, "doc_type": rv.doc_type,
           "size_bytes": rv.size_bytes if not (src and src.kind == "confluence") else None,
           "sections": rv.sections, "pages": rv.pages, "mtime": _iso(rv.mtime), "first_seen": _iso(rv.first_seen),
           "decided_by": rv.decided_by, "decided_at": _iso(rv.decided_at), "note": rv.note}
    out["preview"] = rv.preview if full else rv.preview[:280]
    return out


@router.get("/review")
async def review_list(status: str = "pending", source_id: int | None = None, q: str = "", limit: int = 100,
                      offset: int = 0, _: Principal = Depends(require_engineer),
                      session: AsyncSession = Depends(get_session)):
    if status not in ("pending", "approved", "rejected"):
        raise HTTPException(422, "status: pending | approved | rejected")
    stmt = select(DocReview).where(DocReview.status == status)
    if source_id is not None:
        stmt = stmt.where(DocReview.source_id == source_id)
    rows = list((await session.exec(stmt.order_by(DocReview.path))).all())  # type: ignore[arg-type]
    if q.strip():
        needle = q.strip().casefold()
        rows = [r for r in rows if needle in r.path.casefold() or needle in (r.title or "").casefold()]
    if status != "pending":
        rows.sort(key=lambda r: r.decided_at or r.first_seen, reverse=True)
    srcs = {s.id: s for s in (await session.exec(select(KnowledgeSource))).all()}
    totals_q = select(DocReview.status, func.count()).group_by(DocReview.status)
    totals = {s: n for s, n in (await session.exec(totals_q)).all()}
    by_source: dict = {}
    for r in (await session.exec(select(DocReview.source_id, func.count()).where(DocReview.status == "pending")
                                 .group_by(DocReview.source_id))).all():
        by_source[r[0]] = r[1]
    limit = max(1, min(limit, 500))
    return {"items": [_review_view(r, srcs.get(r.source_id)) for r in rows[offset:offset + limit]],
            "total": len(rows), "totals": {k: totals.get(k, 0) for k in ("pending", "approved", "rejected")},
            "by_source": [{"source_id": k, "source": srcs[k].name if k in srcs else "", "pending": v}
                          for k, v in by_source.items()]}


@router.get("/review/summary")
async def review_summary(_: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    n = (await session.exec(select(func.count()).select_from(DocReview).where(DocReview.status == "pending"))).one()
    return {"pending": n}


@router.get("/review/{rid}")
async def review_item(rid: int, _: Principal = Depends(require_engineer), session: AsyncSession = Depends(get_session)):
    rv = await session.get(DocReview, rid)
    if rv is None:
        raise HTTPException(404, "not in the queue any more (the file was removed or decided)")
    src = await session.get(KnowledgeSource, rv.source_id) if rv.source_id else None
    out = _review_view(rv, src, full=True)
    doc = (await session.exec(select(Document).where(Document.path == rv.path))).first()
    out["learned_version"] = {"title": doc.title, "indexed_at": _iso(doc.indexed_at), "chunks": doc.chunk_count} \
        if doc else None
    return out


@router.post("/review/decide")
async def review_decide(body: DecideIn, bg: BackgroundTasks, admin: Principal = Depends(require_admin),
                        session: AsyncSession = Depends(get_session)):
    if body.decision not in ("approve", "reject"):
        raise HTTPException(422, "decision: approve | reject")
    if body.ids:
        rows = [r for r in (await session.exec(select(DocReview).where(DocReview.id.in_(body.ids)))).all()]  # type: ignore
    elif body.source_id is not None:
        rows = list((await session.exec(select(DocReview).where(DocReview.source_id == body.source_id,
                                                                  DocReview.status == "pending"))).all())
        if body.folder.strip():
            src = await session.get(KnowledgeSource, body.source_id)
            f = ks.clean_rel(body.folder).casefold()
            rows = [r for r in rows if _review_view(r, src)["rel"].casefold().startswith(f + "/")]
    else:
        raise HTTPException(422, "give ids, or a source_id (and optional folder)")
    status = "approved" if body.decision == "approve" else "rejected"
    now = datetime.now(UTC)
    n = forgotten = 0
    for r in rows:
        if r.status == status:
            continue
        if status == "rejected" and r.status == "approved":
            # "stop using" something already learned: forget exactly that version now
            doc = (await session.exec(select(Document).where(Document.path == r.path))).first()
            if doc is not None and doc.sha256 == r.sha256:
                from sqlalchemy import delete

                from app.models import DocChunk

                await session.exec(delete(DocChunk).where(DocChunk.document_id == doc.id))  # type: ignore[arg-type]
                await session.delete(doc)
                forgotten += 1
        r.status, r.decided_by, r.decided_at, r.note = status, admin.username, now, body.note.strip()[:300]
        session.add(r)
        n += 1
    await session.commit()
    await audit(session, admin.username, f"review.{status}", f"{n} item(s)",
                paths=[r.path for r in rows][:50], note=body.note.strip()[:300])
    runs_in = await queue_sync(bg, admin.username) if n and status == "approved" else ""
    await get_bus().publish("review.decided", {"count": n, "status": status})
    return {"decided": n, "status": status, "learning": runs_in, "forgotten": forgotten}
