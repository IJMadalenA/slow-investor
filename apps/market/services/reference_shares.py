"""Fase N-bis: referencia externa de shares en circulación (Oráculo Externo).

Los statements históricos llegan con escalados enfermos (NFLX: 24.5B de
shares statement vs 4.16B reales, x5.87) y la serie es una quimera sin
factor limpio (618M → 2,510M → 25B). La verdad de la ESCALA ACTUAL la da el
mercado: yfinance `sharesOutstanding`. El EPS del filing se queda como está
— es intrínsecamente unitario.
"""

from __future__ import annotations

import logging
from typing import Any

from apps.core.services.client import fetch_cached

logger = logging.getLogger(__name__)


def reference_shares(ticker: str) -> int | None:
    """Shares outstanding reales según el mercado (yfinance), cache 24h.

    None = referencia no disponible (el caller conserva sus shares de
    statement y el guardián de sanidad 25x vela por el resultado).
    """

    def fetch() -> int:
        import yfinance as yf

        info: dict[str, Any] = yf.Ticker(ticker.upper()).info or {}
        shares = int(info.get("sharesOutstanding") or 0)
        if shares <= 0:
            raise ValueError(f"sin sharesOutstanding para {ticker}")
        return shares

    try:
        return fetch_cached(f"yf:shares:{ticker.upper()}", fetch, ttl=86400)
    except Exception:
        logger.warning(
            "reference_shares(%s): yfinance sin referencia — fallback a statement",
            ticker,
            exc_info=True,
        )
        return None
