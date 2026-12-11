from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from app import models  # noqa: F401  (register tables)
from app.config import get_settings


@lru_cache
def get_engine() -> AsyncEngine:
    url = get_settings().sqlalchemy_url
    kw = {} if url.startswith("sqlite") else {"pool_size": 10, "max_overflow": 10, "pool_pre_ping": True}
    return create_async_engine(url, **kw)


@lru_cache
def _sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), class_=AsyncSession, expire_on_commit=False)


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    async with _sessionmaker()() as s:
        yield s


async def get_session() -> AsyncIterator[AsyncSession]:
    async with _sessionmaker()() as s:
        yield s


async def init_db() -> None:
    """Dev convenience: create extension + tables. Production runs `alembic upgrade head`."""
    engine = get_engine()
    async with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(SQLModel.metadata.create_all)
        if engine.dialect.name == "postgresql":
            await conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS docchunk_embedding_hnsw ON docchunk "
                    "USING hnsw (embedding vector_cosine_ops)"
                )
            )
