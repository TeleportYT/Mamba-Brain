"""Alembic env: DB URL comes from Settings (password from OpenBao), never from alembic.ini."""

import asyncio

from alembic import context
from sqlmodel import SQLModel

from app import models  # noqa: F401
from app.config import get_settings
from app.db import get_engine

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
    async with get_engine().connect() as conn:
        await conn.run_sync(_do)


if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_online())
