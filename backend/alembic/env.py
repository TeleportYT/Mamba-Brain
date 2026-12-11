"""Alembic env: DB URL comes from Settings (password from OpenBao), never from alembic.ini."""

import asyncio

from sqlmodel import SQLModel

from alembic import context
from app import models  # noqa: F401
from app.config import get_settings

target_metadata = SQLModel.metadata


def run_offline() -> None:
    context.configure(url=get_settings().sqlalchemy_url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def _do(conn) -> None:
    context.configure(connection=conn, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(get_settings().sqlalchemy_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            await conn.run_sync(_do)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_offline()
elif context.config.attributes.get("connection") is not None:
    # called from app.db.migrate() at startup, inside the app's own event loop and connection
    _do(context.config.attributes["connection"])
else:
    asyncio.run(run_online())
