"""The Networks page: the sites, networks, VRFs and subnets The Watcher believes exist, and the team's corrections.

Everyone signed in can look. Corrections change what The Watcher answers from, so like every other piece of team
knowledge they need an admin. Every change is audited. See app/engine/topology.py."""

from __future__ import annotations

from collections import Counter
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth.ad_ldap import Principal, current_user, require_admin
from app.db import get_session
from app.engine import topology as T
from app.events import audit
from app.models import TopoItem, WatcherJob

router = APIRouter(prefix="/api/topology", tags=["topology"])
Kind = Literal["site", "network", "vrf", "subnet"]
LIVE = ("guess", "confirmed")
PAGE = 200


class ItemIn(BaseModel):
    kind: Kind
    name: str = Field(min_length=1, max_length=120)
    parent_id: int | None = None
    aliases: list[str] = Field(default_factory=list, max_length=20)
    note: str = Field("", max_length=1000)


class ItemPatch(BaseModel):
    kind: Kind | None = None
    name: str | None = Field(None, min_length=1, max_length=120)
    parent_id: int | None = None  # sent as null = not placed anywhere
    aliases: list[str] | None = Field(None, max_length=20)
    note: str | None = Field(None, max_length=1000)


class BulkIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=5000)
    action: Literal["confirm", "reject", "restore", "move"]
    parent_id: int | None = None
    inside: bool = False  # confirm / reject: everything under them too


class MergeIn(BaseModel):
    into: int


def _row(x: TopoItem, tree: T.Tree, kids: Counter | None = None) -> dict[str, Any]:
    d = {k: getattr(x, k) for k in ("id", "kind", "name", "aliases", "note", "parent_id", "state", "origin", "fixed",
                                    "seen", "evidence_count", "updated_by")}
    d["subnets"], d["vlan"] = x.detail.get("subnets", []), x.detail.get("vlan", "")
    d["path"] = [{"id": u.id, "name": u.name, "kind": u.kind} for u in tree.path(x)]
    if kids is not None:
        d["inside"] = kids[x.id]
    if x.state == "merged":
        into = tree.by_id.get(x.merged_into or 0)
        d["merged_into"] = into.name if into else ""
    return d


def _full(x: TopoItem, tree: T.Tree) -> dict[str, Any]:
    up = tree.by_key.get(x.guess.get("parent", ""))
    guess = {"kind": x.guess["kind"], "name": x.guess["name"], "parent": up.name if up else ""} if x.guess else None
    return {**_row(x, tree), "evidence": x.evidence, "guess": guess, "updated_at": x.updated_at,
            "below": len(T.below(tree, {x.id or 0}))}


def _get(tree: T.Tree, item_id: int) -> TopoItem:
    x = tree.by_id.get(item_id)
    if x is None:
        raise HTTPException(404, "not on the map any more")
    return x


@router.get("")
async def overview(user: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    """Sites, networks and VRFs, each with how many subnets it holds (subnets load per item: there can be thousands)."""
    tree = await T.load(session, subnets_of="none")
    live = [x for x in tree.by_id.values() if x.state in LIVE]
    kids: Counter = Counter()
    states: Counter = Counter()
    for parent, state, n in (await session.exec(select(TopoItem.parent_id, TopoItem.state, func.count())
                                                .where(TopoItem.kind == "subnet")
                                                .group_by(TopoItem.parent_id, TopoItem.state))).all():
        states[state] += n
        if state in LIVE:
            kids[parent] += n
    job = await session.get(WatcherJob, "network_map")
    return {"items": [_row(x, tree, kids) for x in sorted(live, key=lambda x: (T.RANK[x.kind], x.name.lower()))
                      if x.kind != "subnet"],
            "counts": {**Counter(x.kind for x in live), "subnet": sum(kids.values())}, "loose_subnets": kids[None],
            "to_check": {**Counter(x.kind for x in live if x.state == "guess"), "subnet": states["guess"]},
            "ruled_out": len(tree.by_id) - len(live) + states["rejected"] + states["merged"],
            "last_run": job.last_run if job else None, "last_status": job.last_status if job else "",
            "can_edit": user.is_admin}


@router.get("/items")
async def items(parent: int | None = None, loose: bool = False, state: Literal["live", "rejected"] = "live",
                q: str = "", offset: int = 0, _: Principal = Depends(current_user),
                session: AsyncSession = Depends(get_session)):
    """Subnets under one item (`parent`) or under none (`loose`), a search over everything (`q`), or what the team
    ruled out or merged away."""
    listing = parent is not None or loose
    tree = await T.load(session, subnets_of=parent if listing else "all")
    rows = [x for x in tree.by_id.values() if (x.state in LIVE) == (state == "live")]
    if parent is not None or loose:
        rows = [x for x in rows if x.kind == "subnet" and x.parent_id == parent]
    if n := T.norm(q):
        rows = [x for x in rows if any(n in T.norm(v) for v in (x.name, *x.aliases, *x.detail.get("subnets", [])))]
    rows.sort(key=lambda x: (T.RANK[x.kind], x.name.lower()))
    return {"items": [_row(x, tree) for x in rows[offset:offset + PAGE]], "total": len(rows)}


@router.get("/{item_id}")
async def one(item_id: int, _: Principal = Depends(current_user), session: AsyncSession = Depends(get_session)):
    tree = await T.load(session)
    return _full(_get(tree, item_id), tree)


async def _do(session: AsyncSession, coro) -> Any:
    try:
        return await coro
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(422, str(exc)) from exc


@router.post("")
async def add(body: ItemIn, admin: Principal = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    tree = await T.load(session)
    x = await _do(session, T.add(session, tree, body.kind, body.name, body.parent_id, admin.username, body.aliases,
                                 body.note))
    await audit(session, admin.username, "topology.add", str(x.id), kind=x.kind, name=x.name)
    return _full(x, await T.load(session))


@router.post("/bulk")
async def bulk(body: BulkIn, admin: Principal = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    tree = await T.load(session)
    n = await _do(session, T.bulk(session, tree, set(body.ids), body.action, admin.username, body.parent_id,
                                  body.inside))
    await audit(session, admin.username, f"topology.{body.action}", ",".join(map(str, body.ids[:20])), changed=n,
                parent=body.parent_id, inside=body.inside)
    return {"changed": n}


@router.patch("/{item_id}")
async def patch(item_id: int, body: ItemPatch, admin: Principal = Depends(require_admin),
                session: AsyncSession = Depends(get_session)):
    tree = await T.load(session)
    x = _get(tree, item_id)
    before = {"kind": x.kind, "name": x.name, "parent": x.parent_id}
    x = await _do(session, T.edit(session, tree, x, body.model_dump(exclude_unset=True), admin.username))
    await audit(session, admin.username, "topology.edit", str(item_id), before=before,
                after={"kind": x.kind, "name": x.name, "parent": x.parent_id})
    return _full(x, tree)


@router.post("/{item_id}/merge")
async def merge(item_id: int, body: MergeIn, admin: Principal = Depends(require_admin),
                session: AsyncSession = Depends(get_session)):
    tree = await T.load(session)
    x, into = _get(tree, item_id), _get(tree, body.into)
    into = await _do(session, T.merge(session, tree, x, into, admin.username))
    await audit(session, admin.username, "topology.merge", str(item_id), into=into.id, name=x.name)
    return _full(into, tree)


@router.post("/{item_id}/reset")
async def reset(item_id: int, admin: Principal = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    tree = await T.load(session)
    x = _get(tree, item_id)
    if x.origin == "team":
        raise HTTPException(422, "a person added this, so there is no guess to go back to")
    x = await T.reset(session, tree, x, admin.username)
    await audit(session, admin.username, "topology.reset", str(item_id), name=x.name)
    return _full(x, tree)


@router.delete("/{item_id}")
async def remove(item_id: int, admin: Principal = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    tree = await T.load(session)
    x = _get(tree, item_id)
    if x.origin != "team":
        raise HTTPException(422, "The Watcher found this one: mark it as not real instead, or it would come back")
    await T.remove(session, tree, x)
    await audit(session, admin.username, "topology.delete", str(item_id), name=x.name)
    return {"ok": True}
