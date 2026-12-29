"""Timeout-guarded async web search wrapper (Tavily / Serper).

Never crashes the graph: returns a structured dict with ok, results, and error.
"""

from __future__ import annotations

from typing import Any

from src import web_text
from src.db.config import settings
from src.tools.http_client import describe_error, get_http_client


async def search_web(query: str, max_results: int = 5) -> dict[str, Any]:
    """Search the web via Tavily (preferred) or Serper using .env credentials."""
    client = get_http_client()

    if settings.tavily_api_key:
        try:
            resp = await client.post(
                "https://api.tavily.com/search",
                json={
                    "api_key": settings.tavily_api_key,
                    "query": query,
                    "max_results": max_results,
                    "search_depth": "basic",
                },
            )
            resp.raise_for_status()
            data = web_text.clean(resp.json())
            results = [
                {
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "snippet": item.get("content", ""),
                }
                for item in data.get("results", [])
            ]
            return {"ok": True, "provider": "tavily", "results": results, "error": None}
        except Exception as exc:
            return {"ok": False, "provider": "tavily", "results": [], "error": describe_error("tavily", exc)}

    if settings.serper_api_key:
        try:
            resp = await client.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": settings.serper_api_key},
                json={"q": query, "num": max_results},
            )
            resp.raise_for_status()
            data = web_text.clean(resp.json())
            results = [
                {
                    "title": item.get("title", ""),
                    "url": item.get("link", ""),
                    "snippet": item.get("snippet", ""),
                }
                for item in data.get("organic", [])
            ]
            return {"ok": True, "provider": "serper", "results": results, "error": None}
        except Exception as exc:
            return {"ok": False, "provider": "serper", "results": [], "error": describe_error("serper", exc)}

    return {
        "ok": False,
        "provider": None,
        "results": [],
        "error": "No web search API key configured (set TAVILY_API_KEY or SERPER_API_KEY in .env).",
    }


async def scrape_page_text(url: str) -> dict[str, Any]:
    """Fetch page text via Firecrawl if configured, else plain HTTP GET."""
    if not url:
        return {"ok": False, "content": "", "error": "Empty URL"}
    client = get_http_client()
    if settings.firecrawl_api_key:
        try:
            resp = await client.post(
                "https://api.firecrawl.dev/v2/scrape",
                headers={"Authorization": f"Bearer {settings.firecrawl_api_key}"},
                json={"url": url, "formats": ["markdown"], "onlyMainContent": False},
            )
            resp.raise_for_status()
            md = (web_text.clean(resp.json()).get("data") or {}).get("markdown") or ""
            return {"ok": True, "provider": "firecrawl", "content": md[:12000], "error": None}
        except Exception as exc:
            return {"ok": False, "provider": "firecrawl", "content": "", "error": describe_error("firecrawl", exc)}
    return {"ok": False, "provider": None, "content": "", "error": "FIRECRAWL_API_KEY not set."}
