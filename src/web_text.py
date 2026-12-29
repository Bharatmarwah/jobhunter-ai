"""Cleaning of text that comes from web pages and provider replies."""

from __future__ import annotations

from typing import Any


def clean(value: Any) -> Any:
    """Remove NULs and lone surrogates, which Postgres cannot store, from nested JSON data."""
    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", "ignore").decode()
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    return value
