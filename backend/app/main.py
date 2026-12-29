"""FastAPI app: REST + SSE live feed + mounted MCP server (/mcp/)."""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.access import router as access_router
from app.api.attachments import router as attachments_router
from app.api.brain_map import router as brain_map_router
from app.api.cases import router as cases_router
from app.api.change_review import router as change_review_router
from app.api.claude_import import router as claude_import_router
from app.api.feedback import router as feedback_router
from app.api.job_runs import router as job_runs_router
from app.api.knowledge_sources import router as sources_router
from app.api.routes import router
from app.api.schedules import router as schedules_router
from app.api.sites import router as sites_router
from app.api.system import router as system_router
from app.api.tac_reports import router as tac_router
from app.api.topology import router as topology_router
from app.config import get_settings
from app.db import migrate
from app.mcp.server import McpAuth, mcp

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


class _NoTokenInAccessLog(logging.Filter):
    """The live feed (EventSource) carries the session token as ?token=: keep it out of the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_TOKEN_RE.sub(r"\1<redacted>", a) if isinstance(a, str) else a for a in record.args)
        return True


_TOKEN_RE = re.compile(r"([?&]token=)[^&\s\"]+")
logging.getLogger("uvicorn.access").addFilter(_NoTokenInAccessLog())

mcp_app = mcp.http_app(path="/")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await migrate()
    from app import sites
    from app.integrations import mcp_servers

    await sites.seed_from_env()  # first start of a release with the Sites page: copy the .env sites once
    from app import knowledge_sources

    await knowledge_sources.seed_from_env()  # same for the Sources page (.env share + import folder)
    await sites.refresh()
    refresher = sites.start_refresher()

    warm = asyncio.create_task(mcp_servers.ensure_fresh())  # list external MCP tools without delaying start-up
    async with mcp_app.lifespan(app):
        yield
    warm.cancel()
    refresher.cancel()
    # Let the cancelled tasks finish while the loop still runs: a task cancelled in the middle of a database call
    # and left for loop shutdown can hang it (seen with aiosqlite).
    await asyncio.gather(warm, refresher, return_exceptions=True)


app = FastAPI(title="Mamba Brain", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",")],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(router)
app.include_router(feedback_router)
app.include_router(brain_map_router)
app.include_router(schedules_router)
app.include_router(change_review_router)
app.include_router(job_runs_router)
app.include_router(access_router)
app.include_router(sites_router)
app.include_router(sources_router)
app.include_router(system_router)
app.include_router(claude_import_router)
app.include_router(tac_router)
app.include_router(topology_router)
app.include_router(attachments_router)
app.include_router(cases_router)
app.mount("/mcp", McpAuth(mcp_app))
