"""FastAPI application entry point for the job_hant multi-agent backend."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.memory import MemorySaver

from src.api.auth import router as auth_router
from src.api.chat import router as chat_router
from src.api.security import check_auth_config, is_development
from src.config import init_llm
from src.db.config import settings
from src.db.pool import (
    close_checkpoint_pool,
    close_db_pool,
    get_create_checkpoint_pool,
    get_create_db_pool,
)
from src.db.repositories.oauth_repo import OAuthTokenRepository
from src.db.repositories.outreach_repo import OutreachRepository
from src.graphs.supervisor import build_master_graph
from src.tools.google_oauth import GoogleTokenManager
from src.tools.http_client import close_http_client, init_http_client

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if sys.platform == "win32" and not isinstance(
        asyncio.get_running_loop(), asyncio.SelectorEventLoop
    ):
        raise RuntimeError(
            "psycopg async requires a SelectorEventLoop on Windows. "
            "Run `python -m src.main` (recommended) or "
            "`uvicorn src.main:app --loop src.loop:selector_loop_factory`."
        )

    check_auth_config()
    init_llm()
    init_http_client()

    pool = await get_create_db_pool()
    app.state.db_pool = pool

    repo = OutreachRepository(pool)
    await repo.ensure_schema()
    app.state.outreach_repo = repo

    oauth_repo = OAuthTokenRepository(pool)
    await oauth_repo.ensure_schema()
    app.state.oauth_repo = oauth_repo
    app.state.google_tokens = GoogleTokenManager(oauth_repo)

    # Prefer durable Postgres checkpointer in isolated 'langgraph' schema.
    checkpointer = None
    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        cp_pool = await get_create_checkpoint_pool()
        checkpointer = AsyncPostgresSaver(cp_pool)
        await checkpointer.setup()
        app.state.checkpoint_pool = cp_pool
        logger.info("Initialized AsyncPostgresSaver checkpointer.")
    except Exception as exc:
        # In memory, pending approvals vanish on restart and are not shared between workers.
        if not is_development():
            raise RuntimeError("The Postgres checkpointer could not start.") from exc
        logger.warning(
            "Falling back to MemorySaver checkpointer (Postgres setup failed: %s)",
            exc,
        )
        checkpointer = MemorySaver()
        app.state.checkpoint_pool = None

    app.state.job_hant_graph = build_master_graph(
        repo=repo, checkpointer=checkpointer, oauth_repo=oauth_repo
    )

    try:
        yield
    finally:
        app.state.job_hant_graph = None
        app.state.outreach_repo = None
        app.state.oauth_repo = None
        app.state.google_tokens = None
        await close_checkpoint_pool()
        app.state.checkpoint_pool = None
        await close_db_pool()
        app.state.db_pool = None
        await close_http_client()


app = FastAPI(title="job_hant Multi-Agent API", lifespan=lifespan)
cors_origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins or ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(chat_router)
app.include_router(auth_router)


if __name__ == "__main__":
    pythonpath = os.environ.get("PYTHONPATH", "")
    paths = [p for p in pythonpath.split(os.pathsep) if p]
    if str(ROOT_DIR) not in paths:
        os.environ["PYTHONPATH"] = os.pathsep.join([str(ROOT_DIR), *paths])
    loop = "src.loop:selector_loop_factory" if sys.platform == "win32" else "asyncio"
    uvicorn.run(
        "src.main:app",
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8000")),
        reload=False,
        loop=loop,
    )
