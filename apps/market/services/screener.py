"""Screener cuantitativo (F32): FMP Stock Screener directo + degradación 402/429.

openbb no expone los filtros de métricas del screener de FMP, así que hablamos
con la API raw (mismo patrón que profile.py para SEC). Si el tier de FMP no
soporta filtros de métricas (402/429), degradamos a filtros de perfil y
post-procesamos con key-metrics-ttm per ticker (cap 50, rate-limited).

ponytail: el crecimiento es YoY de FMP; el escrutinio de CAGR multianual
pertenece al comando evaluate (francotirador), no a la red de arrastre.
"""

from __future__ import annotations

import hashlib
import logging
import time
from typing import Any

import httpx
from django.conf import settings
from django.core.cache import cache

from apps.core.services.client import RATE_LIMIT_DELAYS

logger = logging.getLogger(__name__)

SCREENER_URL = "https://financialmodelingprep.com/api/v3/stock-screener"
KEY_METRICS_URL = "https://financialmodelingprep.com/api/v3/key-metrics-ttm/{}"
TTL = 3600
MAX_SURVIVORS = 50
TIMEOUT = 30.0

FCF_YIELD_MIN = 0.08
DEBT_EQUITY_MAX = 1.0
GROWTH_MIN = 0.10
GROSS_MARGIN_MIN = 0.30

BASE_QUERY: dict[str, Any] = {
    "marketCapMoreThan": 300_000_000,
    "exchange": "NYSE,NASDAQ",
    "isActivelyTrading": "true",
    "isEtf": "false",
}
METRIC_QUERY: dict[str, Any] = {
    "fcfYieldMoreThan": FCF_YIELD_MIN,
    "debtToEquityLowerThan": DEBT_EQUITY_MAX,
    "revenueGrowthMoreThan": GROWTH_MIN,
    "grossProfitMarginMoreThan": GROSS_MARGIN_MIN,
}


class ScreenerUnavailableError(RuntimeError):
    """El tier de FMP no soporta el screener o la cuota está agotada."""


class _TierError(RuntimeError):
    """402/429 de FMP: señal interna para activar la degradación."""


def _cache_key(url: str, params: dict[str, Any]) -> str:
    digest = hashlib.sha1(repr(sorted(params.items())).encode()).hexdigest()[:16]
    return f"fmp:screener:{url.split('/')[-1]}:{digest}"


def _get_json(url: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """GET con caché 1h. 402/429 se traducen a _TierError (sin reintentos).

    fetch_cached reintentaría 3 veces y tragaría el _TierError: aquí la señal de
    tier es la que activa la degradación, no un fallo transitorio.
    """
    merged = {**params, "apikey": settings.FMP_API_KEY}
    cache_key = _cache_key(url, merged)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    resp = httpx.get(url, params=merged, timeout=TIMEOUT)
    if resp.status_code in (402, 403, 429):
        raise _TierError(f"HTTP {resp.status_code}: {resp.text[:160]}")
    resp.raise_for_status()
    payload = resp.json()
    cache.set(cache_key, payload, TTL)
    return payload


def _get_metrics(symbol: str) -> dict[str, Any]:
    """key-metrics-ttm de un ticker. Nunca lanza: {} si no disponible."""
    try:
        rows = _get_json(KEY_METRICS_URL.format(symbol), {})
    except Exception:
        logger.warning("key-metrics no disponible para %s", symbol, exc_info=True)
        return {}
    return rows[0] if rows else {}


def _fcf_yield(metrics: dict[str, Any], price: float | None) -> float | None:
    if metrics.get("fcfYieldTTM") is not None:
        return float(metrics["fcfYieldTTM"])
    fcf_ps = metrics.get("freeCashFlowPerShareTTM")
    if fcf_ps is not None and price:
        return float(fcf_ps) / float(price)
    return None


def _passes_filters(metrics: dict[str, Any], price: float | None) -> bool:
    fcf_yield = _fcf_yield(metrics, price)
    debt = metrics.get("debtToEquityTTM")
    growth = metrics.get("revenueGrowthTTMYoy")
    gross = metrics.get("grossProfitMarginTTM")
    return (
        fcf_yield is not None
        and fcf_yield > FCF_YIELD_MIN
        and debt is not None
        and float(debt) < DEBT_EQUITY_MAX
        and growth is not None
        and float(growth) > GROWTH_MIN
        and gross is not None
        and float(gross) > GROSS_MARGIN_MIN
    )


def screen_market(*, limit: int = 100) -> list[dict[str, Any]]:
    """Universo filtrado: API-side si el tier lo permite, si no degradación."""
    try:
        return _get_json(SCREENER_URL, {**BASE_QUERY, **METRIC_QUERY, "limit": limit})
    except _TierError:
        logger.warning("screener con filtros de métricas no disponible; degradando")
    try:
        base_rows = _get_json(SCREENER_URL, {**BASE_QUERY, "limit": limit})
    except _TierError as exc:
        raise ScreenerUnavailableError(
            "FMP screener no disponible (402/429): sube de tier o espera a que "
            "se renueve la cuota diaria."
        ) from exc
    survivors: list[dict[str, Any]] = []
    for row in base_rows[:MAX_SURVIVORS]:
        symbol = row.get("symbol", "")
        if not symbol:
            continue
        time.sleep(RATE_LIMIT_DELAYS["fmp"])
        metrics = _get_metrics(symbol)
        if metrics and _passes_filters(metrics, row.get("price")):
            survivors.append({**row, **metrics})
    return survivors


def screen_from_universe(tickers: list[str]) -> list[dict[str, Any]]:
    """Plan B (tier sin screener): filtros matemáticos sobre un universo local.

    El usuario aporta la lista de tickers (p. ej. componentes del Russell
    2000 descargados de fuente pública); aquí se aplican los mismos filtros
    vía key-metrics-ttm per ticker, rate-limited y cap 50 supervivientes.
    """
    survivors: list[dict[str, Any]] = []
    for symbol in tickers[: MAX_SURVIVORS * 4]:
        time.sleep(RATE_LIMIT_DELAYS["fmp"])
        metrics = _get_metrics(symbol)
        if metrics and _passes_filters(metrics, None):
            survivors.append({"symbol": symbol, **metrics})
            if len(survivors) >= MAX_SURVIVORS:
                break
    return survivors


def enrich_metrics(tickers: list[str]) -> dict[str, dict[str, Any]]:
    """Métricas por ticker para la tabla del comando (rate-limited, cap 50)."""
    out: dict[str, dict[str, Any]] = {}
    for symbol in tickers[:MAX_SURVIVORS]:
        time.sleep(RATE_LIMIT_DELAYS["fmp"])
        out[symbol] = _get_metrics(symbol)
    return out
