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
        result = obb.equity.fundamental.filings(symbol=symbol, provider="sec")  # ty: ignore
        return result.results if result is not None else None

    raw = fetch_cached(cache_key, fetcher or _fetch, ttl=ttl)
    # Fase G (B-9): shape hostil (dict/str donde se espera lista) fallaba con
    # un TypeError críptico dentro de la comprensión. El error estructurado
    # nombra la forma recibida y propaga limpio vía run_ingest_steps (sin
    # bloqueo estructural: TypeError no clasifica como defecto del ticker).
    if raw is not None and not isinstance(raw, (list, tuple)):
        raise TypeError(
            f"shape hostil en filings de {symbol}: {type(raw).__name__} en vez de lista"
        )
    return [dict(item) for item in raw] if raw else []
