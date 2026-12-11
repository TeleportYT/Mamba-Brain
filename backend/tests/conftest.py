import os
import tempfile

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ.update({
    "MAMBA_DEMO_MODE": "true",
    "MAMBA_DATABASE_URL": f"sqlite+aiosqlite:///{_db.name}",
    "MAMBA_REDIS_URL": "memory://",
    "MAMBA_EMBEDDER": "hash",
    "MAMBA_LLM_PROVIDER": "stub",
    "BAO_APPROLE_DIR": "/nonexistent",
})

import pytest  # noqa: E402

from app.db import init_db  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _schema():
    import asyncio

    asyncio.run(init_db())
