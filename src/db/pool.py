"""Async global PostgreSQL connection pools using psycopg_pool."""

import asyncio
import logging

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from src.db.config import settings

logger = logging.getLogger(__name__)

pool: AsyncConnectionPool | None = None
_pool_lock = asyncio.Lock()

checkpoint_pool: AsyncConnectionPool | None = None
_checkpoint_pool_lock = asyncio.Lock()


async def get_create_db_pool() -> AsyncConnectionPool:
    """Create and open the shared application pool once inside an asyncio.Lock."""
    global pool
    if pool is not None:
        return pool

    async with _pool_lock:
        if pool is None:
            created = AsyncConnectionPool(
                conninfo=settings.database_url,
                min_size=settings.db_min_pool_size,
                max_size=settings.db_max_pool_size,
                timeout=settings.db_pool_timeout_seconds,
                open=False,
                kwargs={
                    "row_factory": dict_row,
                    "options": f"-c statement_timeout={settings.db_statement_timeout_ms}",
                },
            )
            await created.open(wait=True, timeout=10)
            pool = created
            logger.info(
                "Opened DB pool (min=%s, max=%s)",
                settings.db_min_pool_size,
                settings.db_max_pool_size,
            )

    return pool


async def close_db_pool() -> None:
    """Close the application pool and reset global reference to None."""
    global pool
    async with _pool_lock:
        if pool is not None:
            await pool.close()
            pool = None
            logger.info("Closed DB pool.")


async def get_create_checkpoint_pool() -> AsyncConnectionPool:
    """Dedicated autocommit pool isolated to the LangGraph checkpoint schema."""
    global checkpoint_pool
    if checkpoint_pool is not None:
        return checkpoint_pool

    schema = settings.db_checkpoint_schema
    async with _checkpoint_pool_lock:
        if checkpoint_pool is None:
            # Ensure isolated schema exists before opening pooled search_path connections.
            import psycopg

            async with await psycopg.AsyncConnection.connect(
                settings.database_url, autocommit=True
            ) as conn:
                await conn.execute(
                    psycopg.sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                        psycopg.sql.Identifier(schema)
                    )
                )

            created = AsyncConnectionPool(
                conninfo=settings.database_url,
                min_size=settings.checkpoint_min_pool_size,
                max_size=settings.checkpoint_max_pool_size,
                timeout=settings.db_pool_timeout_seconds,
                open=False,
                kwargs={
                    "autocommit": True,
                    "prepare_threshold": 0,
                    "row_factory": dict_row,
                    "options": f"-c search_path={schema},public",
                },
            )
            await created.open(wait=True, timeout=10)
            checkpoint_pool = created
            logger.info(
                "Opened LangGraph checkpoint pool (schema=%s, min=%s, max=%s)",
                schema,
                settings.checkpoint_min_pool_size,
                settings.checkpoint_max_pool_size,
            )

    return checkpoint_pool


async def close_checkpoint_pool() -> None:
    """Close the checkpoint pool and reset global reference to None."""
    global checkpoint_pool
    async with _checkpoint_pool_lock:
        if checkpoint_pool is not None:
            await checkpoint_pool.close()
            checkpoint_pool = None
            logger.info("Closed LangGraph checkpoint pool.")
