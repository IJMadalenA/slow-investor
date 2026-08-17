"""Wrappers SEC sobre openbb-sec.

El fetcher es inyectable para tests sin red; en runtime usa openbb.
En openbb 4.7 el router SEC vive bajo `equity.fundamental` (provider sec).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from openbb import obb

from apps.core.services.client import fetch_cached


def get_company_filings(
    ticker: str,
    *,
    ttl: int = 3600,
    fetcher: Callable[[], Any] | None = None,
) -> list[dict[str, Any]]:
    symbol = ticker.upper()
    cache_key = f"openbb:sec:company_filings:{symbol}"

    def _fetch() -> Any:
        from apps.core.services.sec_mapper import ticker_to_cik

        resolved = ticker_to_cik(symbol)
        result = obb.equity.fundamental.filings(symbol=resolved, provider="sec")  # ty: ignore
        return result.results if result is not None else None

    raw = fetch_cached(cache_key, fetcher or _fetch, ttl=ttl)
    return [dict(item) for item in raw] if raw else []
