"""Uvicorn-compatible event-loop factory.

psycopg v3 async connections cannot run on Windows' default ProactorEventLoop.
Uvicorn 0.58 selects ProactorEventLoop for single-process `--loop asyncio` on
Windows, so we pass this factory explicitly when launching the server.
"""

from __future__ import annotations

import asyncio
import selectors


def selector_loop_factory() -> asyncio.AbstractEventLoop:
    return asyncio.SelectorEventLoop(selectors.SelectSelector())
