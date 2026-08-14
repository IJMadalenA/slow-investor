"""Radar geopolítico: noticias vía SearXNG interno (sin APIs de pago).

Defensivo por diseño: SearXNG caído, timeout o respuesta no-JSON → lista vacía.
Nunca lanza.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx

SEARXNG_BASE_URL = "http://searxng:8080"
QUERY_TEMPLATE = "{name} stock news OR tariffs OR regulations"
MAX_RESULTS = 7
TIMEOUT_SECONDS = 10.0

Fetcher = Callable[[str], httpx.Response]


def get_company_news(
    ticker: str,
    company_name: str,
    *,
    fetcher: Fetcher | None = None,
) -> list[dict[str, str]]:
    """Busca noticias de una empresa en el SearXNG interno.

    Devuelve hasta 7 items {title, snippet, url}. Cualquier fallo (red,
    timeout, parseo) devuelve [] sin lanzar.
    """
    name = company_name or ticker
    query = quote(QUERY_TEMPLATE.format(name=name))
    url = f"{SEARXNG_BASE_URL}/search?q={query}&format=json"
    try:
        response = fetcher(url) if fetcher is not None else httpx.get(url, timeout=TIMEOUT_SECONDS)
        if response.status_code != 200:
            return []
        payload = json.loads(response.text)
    except (httpx.HTTPError, json.JSONDecodeError, ValueError, RuntimeError):
        return []

    if not isinstance(payload, dict):
        return []
    results: Any = payload.get("results", [])
    if not isinstance(results, list):
        return []

    news: list[dict[str, str]] = []
    for item in results[:MAX_RESULTS]:
        if not isinstance(item, dict):
            continue
        entry = {
            "title": str(item.get("title") or ""),
            "snippet": str(item.get("snippet") or item.get("content") or ""),
            "url": str(item.get("url") or ""),
        }
        if entry["title"] or entry["url"]:
            news.append(entry)
    return news
