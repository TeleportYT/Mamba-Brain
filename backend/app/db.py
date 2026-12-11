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
    """Create the extension, any missing tables and indexes (idempotent; never alters a table)."""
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


async def migrate() -> None:
    """Bring the schema to the version this release expects, on every start.

    Postgres: `alembic upgrade head`. A database made before migrations ran at startup (tables, no
    alembic_version) is stamped at 0001 first. Then init_db() adds any new table or index (it never
    alters existing ones; column changes are explicit migrations). Other databases (tests): init_db().
    """
    from pathlib import Path

    from sqlalchemy import inspect

    engine = get_engine()
    if engine.dialect.name != "postgresql":
        await init_db()
        return
    from alembic.config import Config

    from alembic import command

    root = Path(__file__).resolve().parent.parent
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))

    def run(sync_conn) -> None:
        insp = inspect(sync_conn)
        cfg.attributes["connection"] = sync_conn
        if insp.has_table("alert") and not insp.has_table("alembic_version"):
            command.stamp(cfg, "0001")
        command.upgrade(cfg, "head")

    async with engine.begin() as conn:
        await conn.run_sync(run)
    await init_db()
