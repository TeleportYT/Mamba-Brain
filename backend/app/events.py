"""Live UI event bus over Redis pub/sub (falls back to in-process for tests)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from app.config import get_settings

log = logging.getLogger("mamba.events")
CHANNEL = "mamba:events"


class EventBus:
    def __init__(self, url: str | None):
        self.url = url
        self._redis = None
        self._local: set[asyncio.Queue] = set()

    async def _r(self):
        if self._redis is None and self.url:
            import redis.asyncio as aioredis

            self._redis = aioredis.from_url(self.url, decode_responses=True)
        return self._redis

    async def publish(self, kind: str, data: dict[str, Any] | None = None) -> None:
        msg = json.dumps(
            {"kind": kind, "at": datetime.now(UTC).isoformat(), "data": data or {}}, default=str
        )
        for q in list(self._local):
            q.put_nowait(msg)
        try:
            r = await self._r()
            if r is not None:
                await r.publish(CHANNEL, msg)
        except Exception as exc:  # redis down must never break a job
            log.debug("publish failed: %s", exc)

    async def subscribe(self) -> AsyncIterator[str]:
        r = None
        try:
            r = await self._r()
        except Exception:
            r = None
        if r is None:
            q: asyncio.Queue = asyncio.Queue()
            self._local.add(q)
            try:
                while True:
                    yield await q.get()
            finally:
                self._local.discard(q)
        else:
            pubsub = r.pubsub()
            await pubsub.subscribe(CHANNEL)
            try:
                async for m in pubsub.listen():
                    if m.get("type") == "message":
                        yield m["data"]
            finally:
                await pubsub.unsubscribe(CHANNEL)
                await pubsub.aclose()

    async def set_state(self, key: str, value: Any, ttl_s: int = 300) -> None:
        """Small shared state (e.g. connected MCP clients) visible to all processes."""
        try:
            r = await self._r()
            if r is not None:
                await r.set(f"mamba:state:{key}", json.dumps(value, default=str), ex=ttl_s)
        except Exception:
            pass

    async def get_state(self, pattern: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        try:
            r = await self._r()
            if r is None:
                return out
            async for k in r.scan_iter(f"mamba:state:{pattern}"):
                v = await r.get(k)
                if v:
                    out[k.removeprefix("mamba:state:")] = json.loads(v)
        except Exception:
            pass
        return out


_bus: EventBus | None = None


def get_bus() -> EventBus:
    global _bus
    if _bus is None:
        s = get_settings()
        _bus = EventBus(None if s.redis_url == "memory://" else s.redis_url)
    return _bus


async def audit(session, actor: str, action: str, target: str = "", **detail: Any) -> None:
    from app.models import AuditLog

    session.add(AuditLog(actor=actor, action=action, target=target, detail=detail))
    await session.commit()
