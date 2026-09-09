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
from apps.filings.services.dei_shares import dei_shares_outstanding

logger = logging.getLogger(__name__)

# FMP migró los /api/v3/* a legacy el 2025-08-31 (403 para todos): la base
# viva es /stable. El screener de la API estable exige tier superior (402);
# screen_market degrada con gracia por diseño.
SCREENER_URL = "https://financialmodelingprep.com/stable/company-screener"
KEY_METRICS_URL = "https://financialmodelingprep.com/stable/key-metrics-ttm"
TTL = 3600
MAX_SURVIVORS = 50
TIMEOUT = 30.0

FCF_YIELD_MIN = 0.08
DEBT_EQUITY_MAX = 1.0
GROWTH_MIN = 0.10
GROSS_MARGIN_MIN = 0.30

# F34.10: guardas de sanidad de magnitud. BUDA declaró shares en miles
# (14,000 reales ~14M) → cap $125K y FCF yield 2319% pasaron todos los
# controles de signo. Ninguna Nasdaq/NYSE viva cotiza bajo $5M y ningún
# negocio real rinde >50% en FCF yield: por debajo/arriba es basura.
MARKET_CAP_MIN = 5_000_000
FCF_YIELD_MAX = 0.50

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
        rows = _get_json(KEY_METRICS_URL, {"symbol": symbol})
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


def _passes_firewall(metrics: dict[str, Any], symbol: str = "") -> bool:
    """Cortafuegos matemático (F32.3): mata falsos positivos de ingesta corrupta.

    NTNX/RGEN: la ingesta SEC falló y produjo métricas imposibles (market cap
    nulo o D/E negativo por equity negativo). Sin saneamiento fiable, descartar
    es la única defensa: sin datos verificables no hay inversión.
    """
    market_cap = metrics.get("marketCapTTM")
    if market_cap is None or float(market_cap) <= 0:
        logger.warning("%s - Descartado: market cap no verificable", symbol)
        return False
    if float(market_cap) < MARKET_CAP_MIN:
        logger.warning("%s - Descartado: market cap imposible (%.0f)", symbol, float(market_cap))
        return False
    debt = metrics.get("debtToEquityTTM")
    if debt is not None and float(debt) < 0:
        logger.warning("%s - Descartado: Debt/Equity negativo", symbol)
        return False
    fcf_yield = metrics.get("fcfYieldTTM")
    if fcf_yield is not None and float(fcf_yield) > FCF_YIELD_MAX:
        logger.warning("%s - Descartado: FCF Yield imposible (%s)", symbol, fcf_yield)
        return False
    return True


def _passes_filters(metrics: dict[str, Any], price: float | None, symbol: str = "") -> bool:
    if not _passes_firewall(metrics, symbol):
        return False
    fcf_yield = _fcf_yield(metrics, price)
    if fcf_yield is None or fcf_yield <= FCF_YIELD_MIN:
        logger.warning("%s - Descartado: FCF Yield insuficiente (%s)", symbol, fcf_yield)
        return False
    debt = metrics.get("debtToEquityTTM")
    if debt is None or float(debt) >= DEBT_EQUITY_MAX:
        logger.warning("%s - Descartado: Debt/Equity alto (%s)", symbol, debt)
        return False
    growth = metrics.get("revenueGrowthTTMYoy")
    if growth is None or float(growth) <= GROWTH_MIN:
        logger.warning("%s - Descartado: crecimiento insuficiente (%s)", symbol, growth)
        return False
    gross = metrics.get("grossProfitMarginTTM")
    if gross is None or float(gross) <= GROSS_MARGIN_MIN:
        logger.warning("%s - Descartado: margen bruto bajo (%s)", symbol, gross)
        return False
    return True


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
        if metrics and _passes_filters(
            {**metrics, "marketCapTTM": row.get("marketCap")}, row.get("price"), symbol
        ):
            survivors.append({**row, **metrics})
    return survivors


def screen_from_universe(tickers: list[str]) -> list[dict[str, Any]]:
    """Plan B (tier FMP sin screener ni metrics): filtros sobre datos propios.

    El tier bloqueó stock-screener (403) y key-metrics (legacy 403 / premium
    402): la única fuente fiable es nuestra cascada SEC→FMP. Por ticker se
    ingieren statements anuales + precios y se computan los 4 filtros en local
    (FCF = OCF - capex; D/E, crecimiento YoY y margen bruto desde XBRL).
    """
    from apps.core.services.pipeline import run_ingest_steps
    from apps.filings.models import Company
    from apps.filings.services.ingestion import ingest_company
    from apps.fundamentals.services.statements import ingest_statements
    from apps.market.services.prices import ingest_prices

    survivors: list[dict[str, Any]] = []
    for symbol in tickers:
        steps = [
            ("filings", lambda s=symbol: ingest_company(s)),
            ("financials annual", lambda s=symbol: ingest_statements(s, "income", period="annual")),
            (
                "financials annual",
                lambda s=symbol: ingest_statements(s, "balance", period="annual"),
            ),
            ("financials annual", lambda s=symbol: ingest_statements(s, "cash", period="annual")),
            ("prices", lambda s=symbol: ingest_prices(s)),
        ]
        errors = run_ingest_steps(symbol, steps)
        if errors:
            continue
        time.sleep(0.2)  # cortesía SEC
        company_row = Company.objects.filter(ticker=symbol).first()
        metrics = _db_metrics(company_row) if company_row is not None else None
        if metrics and _passes_filters(metrics, None, symbol):
            survivors.append({"symbol": symbol, **metrics})
    return survivors


def enrich_metrics(tickers: list[str]) -> dict[str, dict[str, Any]]:
    """Métricas para la tabla del comando, calculadas desde la DB local."""
    from apps.filings.models import Company

    out: dict[str, dict[str, Any]] = {}
    for symbol in tickers[:MAX_SURVIVORS]:
        company = Company.objects.filter(ticker=symbol).first()
        if company is not None:
            metrics = _db_metrics(company)
            if metrics is not None and _passes_firewall(metrics, symbol):
                out[symbol] = metrics
    return out


def _db_metrics(company: Any) -> dict[str, Any] | None:
    """Los 4 filtros computados desde statements XBRL + último precio."""
    from apps.fundamentals.models import Statement
    from apps.fundamentals.services.ratios import _div
    from apps.market.models import DailyPrice

    incomes = Statement.objects.filter(
        company=company, statement_type="income", fiscal_period="FY"
    ).order_by("-period_end")
    balance = (
        Statement.objects.filter(company=company, statement_type="balance", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    cash = (
        Statement.objects.filter(company=company, statement_type="cash", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    if not incomes or balance is None or cash is None:
        return None
    latest = incomes[0]
    previous = incomes[1] if len(incomes) > 1 else None
    data = latest.data or {}
    prev_data = (previous.data or {}) if previous else {}
    revenue = data.get("total_revenue")
    prev_revenue = prev_data.get("total_revenue")
    gross = data.get("total_gross_profit")
    liabilities = (balance.data or {}).get("total_liabilities")
    equity = (balance.data or {}).get("total_equity")
    ocf = (cash.data or {}).get("net_cash_from_operating_activities")
    capex = (cash.data or {}).get("purchase_of_plant_property_and_equipment")
    fcf: float | None = None
    if isinstance(ocf, (int, float)) and isinstance(capex, (int, float)):
        fcf = float(ocf) - abs(float(capex))
    price_row = DailyPrice.objects.filter(company=company).order_by("-trade_date").first()
    shares = data.get("weighted_ave_diluted_shares_os") or data.get("weighted_ave_basic_shares_os")
    market_cap: float | None = None
    if (
        price_row is not None
        and price_row.close is not None
        and float(price_row.close) > 0
        and isinstance(shares, (int, float))
        and float(shares) > 0
    ):
        market_cap = float(price_row.close) * float(shares)
    if market_cap is None:
        # F37.1/ONON: statements IFRS sin shares → shares de portada (dei) x precio.
        dei = dei_shares_outstanding(company.cik)
        if price_row is not None and price_row.close and dei is not None:
            market_cap = float(price_row.close) * dei
    growth: float | None = None
    if isinstance(revenue, (int, float)) and isinstance(prev_revenue, (int, float)):
        growth = _div(float(revenue) - float(prev_revenue), prev_revenue)
    return {
        "fcfYieldTTM": _div(fcf, market_cap) if fcf is not None else None,
        "debtToEquityTTM": _div(liabilities, equity),
        "revenueGrowthTTMYoy": growth,
        "grossProfitMarginTTM": _div(gross, revenue),
        "marketCapTTM": market_cap,
    }
