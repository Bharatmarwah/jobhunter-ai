"""LLM initialization using settings loaded from .env.

Provides a single shared ChatGoogleGenerativeAI instance plus a concurrency
semaphore so 100+ simultaneous requests do not overwhelm the provider.
"""

from __future__ import annotations

import asyncio
from typing import Any

from langchain_google_genai import ChatGoogleGenerativeAI

from src.db.config import settings

_llm_instance: ChatGoogleGenerativeAI | None = None
_llm_semaphore: asyncio.Semaphore | None = None


def init_llm() -> ChatGoogleGenerativeAI | None:
    """Initialize the shared Gemini LLM instance once at startup."""
    global _llm_instance, _llm_semaphore
    _llm_semaphore = asyncio.Semaphore(settings.llm_max_concurrency)
    if not settings.google_api_key:
        _llm_instance = None
        return None
    _llm_instance = ChatGoogleGenerativeAI(
        model=settings.llm_model,
        api_key=settings.google_api_key,
        temperature=settings.llm_temperature,
        timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )
    return _llm_instance


def get_llm() -> ChatGoogleGenerativeAI | None:
    if _llm_instance is None:
        return init_llm()
    return _llm_instance


def _get_semaphore() -> asyncio.Semaphore:
    global _llm_semaphore
    if _llm_semaphore is None:
        _llm_semaphore = asyncio.Semaphore(settings.llm_max_concurrency)
    return _llm_semaphore


async def ainvoke_llm(messages: list[Any]) -> Any | None:
    """Invoke the shared LLM under a concurrency limit; return None if unset."""
    llm = get_llm()
    if llm is None:
        return None
    async with _get_semaphore():
        return await llm.ainvoke(messages)
