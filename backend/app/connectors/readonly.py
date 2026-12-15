from __future__ import annotations

import logging
import ssl
from collections.abc import AsyncIterator
from typing import Any

import httpx

log = logging.getLogger("mamba.connectors")

ALLOWED_METHODS = frozenset({"GET"})


class ReadOnlyViolation(RuntimeError):
    """Raised if anything tries to send a non-GET request to infrastructure."""


class ReadOnlyTransport(httpx.AsyncBaseTransport):
    """Transport-level guard: the last line of defence before the network."""

    def __init__(self, inner: httpx.AsyncBaseTransport):
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method.upper() not in ALLOWED_METHODS:
            log.error("BLOCKED %s %s", request.method, request.url)
            raise ReadOnlyViolation(f"Mamba Brain is read-only: refused {request.method} {request.url.path}")
        if request.content:
            raise ReadOnlyViolation("Mamba Brain is read-only: GET requests may not carry a body")
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def ssl_context(verify: bool | str | ssl.SSLContext) -> bool | ssl.SSLContext:
    """A CA-bundle path becomes an SSLContext trusting the standard public roots PLUS that
    (internal) CA. `create_default_context(cafile=...)` alone would trust ONLY the internal
    CA and break any public endpoint, e.g. the NVIDIA dev API."""
    if isinstance(verify, str):
        import certifi

        ctx = ssl.create_default_context(cafile=certifi.where())
        ctx.load_verify_locations(cafile=verify)
        return ctx
    return verify


class ReadOnlyClient:
    """A deliberately tiny HTTP surface. There is no method here that can
    express anything but GET, and the underlying httpx client is private."""

    __slots__ = ("_http", "name")

    def __init__(
        self,
        name: str,
        base_url: str,
        *,
        headers: dict[str, str] | None = None,
        auth: httpx.Auth | None = None,
        verify: bool | str | ssl.SSLContext = True,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        inner = transport or httpx.AsyncHTTPTransport(verify=ssl_context(verify), retries=2)
        self.name = name
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            auth=auth,
            timeout=timeout,
            transport=ReadOnlyTransport(inner),
            follow_redirects=False,
        )

    def set_header(self, name: str, value: str) -> None:
        """Set a request header for later GETs (Avi: the API version detected on the controller)."""
        self._http.headers[name] = value

    async def get_json(self, path: str | httpx.URL, params: dict[str, Any] | None = None) -> Any:
        r = await self._http.get(path, params=params)
        r.raise_for_status()
        return r.json()

    async def get_paged(self, path: str, params: dict[str, Any] | None = None,
                        max_pages: int = 500) -> AsyncIterator[dict]:
        """Avi-style pagination: {"results": [...], "next": "<absolute url>"}.

        `next` is only followed when it points at the same host as base_url, so a
        malicious/misconfigured controller cannot redirect our credentials."""
        base = self._http.base_url
        url: str | httpx.URL = path
        p = params
        for _ in range(max_pages):
            data = await self.get_json(url, p)  # type: ignore[arg-type]
            for item in data.get("results", []):
                yield item
            nxt = data.get("next")
            if not nxt:
                break
            u = base.join(nxt) if nxt.startswith("/") else httpx.URL(nxt)
            if (u.scheme, u.host, u.port) != (base.scheme, base.host, base.port):
                log.warning("%s: ignoring off-host pagination link %s", self.name, nxt)
                break
            url, p = u, None

    async def aclose(self) -> None:
        await self._http.aclose()
