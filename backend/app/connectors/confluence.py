"""Confluence Server / Data Center client (READ-ONLY): spaces, the current pages of a space, a page's body.

Only GET, through ReadOnlyClient. Login (set on the Sources page, kept in OpenBao secret/mamba/sites/knowledge-<id>):
either `token` (a personal access token, sent as Bearer; Confluence 7.9 and later) or `username` + `password`
(HTTP Basic). A read-only account that can view the chosen spaces is enough.

Endpoints used:
  GET {base}/rest/api/space?type=global&limit=&start=          spaces (browse)
  GET {base}/rest/api/content?spaceKey=&type=page&expand=version&limit=&start=      page list (cheap)
  GET {base}/rest/api/content/{id}?expand=body.storage,version,space,ancestors      one page
"""

from __future__ import annotations

import base64
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx

from app.connectors.readonly import ReadOnlyClient

log = logging.getLogger("mamba.connectors.confluence")
PAGE = 100
MAX_PAGES_PER_SPACE = 50000


class LoginMissing(RuntimeError):
    """No Confluence login stored for this source yet."""


def auth_header(sec: dict[str, Any]) -> str:
    tok = str(sec.get("token") or "").strip()
    if tok:
        return f"Bearer {tok}"
    user, pw = str(sec.get("username") or "").strip(), str(sec.get("password") or "")
    if user and pw:
        return "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
    raise LoginMissing("no Confluence login set: add a personal access token, or a username and password")


@dataclass
class PageRef:
    id: str
    title: str
    version: int
    when: str  # ISO time of the current version
    space: str


class ConfluenceClient:
    def __init__(self, base_url: str, sec: dict[str, Any], *, verify: Any = True,
                 transport: httpx.AsyncBaseTransport | None = None, timeout: float = 30.0):
        self.base = base_url.rstrip("/")
        self._c = ReadOnlyClient("confluence", self.base, verify=verify, timeout=timeout, transport=transport,
                                 headers={"Authorization": auth_header(sec), "Accept": "application/json"})

    async def __aenter__(self) -> ConfluenceClient:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._c.aclose()

    async def _paged(self, path: str, params: dict[str, Any], limit: int) -> AsyncIterator[dict]:
        start = 0
        while start < limit:
            data = await self._c.get_json(path, {**params, "limit": PAGE, "start": start})
            results = data.get("results") or []
            for r in results:
                yield r
            size = int(data.get("size", len(results)))
            links = data.get("_links")
            # a server may cap `limit` below ours: follow `_links.next` when it is there, else stop on a short page
            more = bool(links.get("next")) if isinstance(links, dict) else size >= PAGE
            if not results or not more:
                break
            start += size

    async def spaces(self, limit: int = 2000) -> list[dict[str, str]]:
        out = []
        async for s in self._paged("/rest/api/space", {}, limit):
            out.append({"key": str(s.get("key", "")), "name": str(s.get("name", "")),
                        "type": str(s.get("type", ""))})
        return out

    async def pages(self, space: str, limit: int = MAX_PAGES_PER_SPACE) -> AsyncIterator[PageRef]:
        params = {"spaceKey": space, "type": "page", "status": "current", "expand": "version"}
        async for p in self._paged("/rest/api/content", params, limit):
            v = p.get("version") or {}
            yield PageRef(str(p.get("id")), str(p.get("title", "")), int(v.get("number") or 0),
                          str(v.get("when") or ""), space)

    async def page(self, page_id: str) -> dict[str, Any]:
        return await self._c.get_json(f"/rest/api/content/{page_id}",
                                      {"expand": "body.storage,version,space,ancestors"})

    def page_url(self, page_id: str) -> str:
        return f"{self.base}/pages/viewpage.action?pageId={page_id}"
