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
    "MAMBA_LDAP_ADMIN_GROUP": "Mamba-Admins",  # compose/config default to empty (H5); tests use these names
    "MAMBA_LDAP_ENGINEER_GROUP": "Mamba-Engineers",
    "MAMBA_APIC_CACHE_S": "0",  # tests poll fixtures back to back; the cache has its own tests
})

import pytest  # noqa: E402

from app.db import init_db  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _schema():
    import asyncio

    asyncio.run(init_db())


@pytest.fixture(autouse=True)
def _sites_from_env():
    """Each test starts from the .env sites (an app lifespan in an earlier test loads the table)."""
    from app import sites

    sites.set_snapshot(None)
    yield
    sites.set_snapshot(None)
