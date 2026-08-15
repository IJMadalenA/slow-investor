"""Ingestión de estados financieros XBRL vía openbb (SEC primario, FMP fallback).

Cascada anti-NULL: si SEC devuelve campos críticos nulos, se reintenta
con FMP y se mapean sus nombres de campo a los canónicos de SEC.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from datetime import date
from typing import Any

from openbb import obb

from apps.core.services.client import UpstreamError, cascade, fetch_cached
from apps.core.services.json import to_json_safe
from apps.filings.models import Company
from apps.fundamentals.models import Statement

logger = logging.getLogger(__name__)

STATEMENT_TYPES = ("income", "balance", "cash")

# ponytail: sleep mitiga el rate-limit POR MINUTO de FMP; el cap diario lo
# absorbe la cascada (SEC se mantiene si FMP también falla).
FMP_REQUEST_DELAY = 1.5

_CRITICAL_FIELDS: dict[str, tuple[str, ...]] = {
    "income": ("total_revenue", "net_income"),
    "balance": ("total_assets", "total_liabilities"),
    "cash": ("net_cash_from_operating_activities",),
}

_FMP_TO_SEC_MAP: dict[str, str] = {
    "revenue": "total_revenue",
    "cost_of_revenue": "total_cost_of_revenue",
    "gross_profit": "total_gross_profit",
    "weighted_average_diluted_shares_outstanding": "weighted_ave_diluted_shares_os",
    "weighted_average_basic_shares_outstanding": "weighted_ave_basic_shares_os",
    "purchase_of_property_plant_and_equipment": "purchase_of_plant_property_and_equipment",
}


def _fetch_from_provider(
    symbol: str,
    statement_type: str,
    provider: str,
    *,
    period: str = "annual",
) -> list[dict[str, Any]]:
    funcs = {
        "income": obb.equity.fundamental.income,  # ty: ignore
        "balance": obb.equity.fundamental.balance,  # ty: ignore
        "cash": obb.equity.fundamental.cash,  # ty: ignore
    }
    if provider == "fmp":
        time.sleep(FMP_REQUEST_DELAY)
    kwargs: dict[str, Any] = {"symbol": symbol, "provider": provider}
    if period == "quarter":
        kwargs["period"] = "quarterly"
    result = funcs[statement_type](**kwargs)
    if result is None:
        return []
    return [to_json_safe(dict(item)) for item in result.results]


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    return isinstance(value, float) and not math.isfinite(value)


def _is_incomplete(items: list[dict[str, Any]], statement_type: str) -> bool:
    if not items:
        return True
    return any(_is_missing(items[0].get(field)) for field in _CRITICAL_FIELDS[statement_type])


def _map_fmp(item: dict[str, Any]) -> dict[str, Any]:
    mapped = dict(item)
    if "bottom_line_net_income" in mapped:
        mapped["net_income"] = mapped.pop("bottom_line_net_income")
    elif "consolidated_net_income" in mapped:
        mapped["net_income"] = mapped.pop("consolidated_net_income")
    for fmp_key, sec_key in _FMP_TO_SEC_MAP.items():
        if fmp_key in mapped:
            mapped[sec_key] = mapped.pop(fmp_key)
    return mapped


def _obb_fetch(symbol: str, statement_type: str, *, period: str = "annual") -> list[dict[str, Any]]:
    items = _fetch_from_provider(symbol, statement_type, "sec", period=period)
    if period == "annual" and _is_incomplete(items, statement_type):
        logger.warning(
            "SEC data incomplete for %s (%s), trying FMP then Tiingo", symbol, statement_type
        )
        from django.conf import settings

        providers: list[tuple[str, Callable[[], list[dict[str, Any]]]]] = [
            (
                "fmp",
                lambda: [_map_fmp(i) for i in _fetch_from_provider(symbol, statement_type, "fmp")],
            )
        ]
        if settings.TIINGO_TOKEN:
            providers.append(
                ("tiingo", lambda: _fetch_from_provider(symbol, statement_type, "tiingo"))
            )
        try:
            alt_items = cascade(providers, log_label=f"statements {symbol} {statement_type}")
        except UpstreamError:
            logger.error(
                "FMP/Tiingo unavailable for %s (%s), keeping SEC data", symbol, statement_type
            )
            alt_items = []
        if not _is_incomplete(alt_items, statement_type):
            return alt_items
        if alt_items:
            logger.error(
                "FMP/Tiingo data also incomplete for %s (%s), keeping SEC data",
                symbol,
                statement_type,
            )
    return items


def fetch_statements(
    ticker: str,
    statement_type: str,
    *,
    ttl: int = 3600,
    fetcher: Callable[[], Any] | None = None,
    period: str = "annual",
) -> list[dict[str, Any]]:
    symbol = ticker.upper()
    cache_key = f"openbb:sec:{statement_type}:{period}:{symbol}"
    raw = fetch_cached(
        cache_key, fetcher or (lambda: _obb_fetch(symbol, statement_type, period=period)), ttl=ttl
    )
    return [to_json_safe(dict(item)) for item in raw] if raw else []


def parse_period_end(item: dict[str, Any]) -> date | None:
    value = item.get("period_ending")
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def ingest_statements(
    ticker: str,
    statement_type: str,
    *,
    fetcher: Callable[[], Any] | None = None,
    period: str = "annual",
) -> tuple[int, int]:
    """Upsert de statements por unique constraint. Devuelve (created, existing)."""
    symbol = ticker.upper().strip()
    company, _ = Company.objects.get_or_create(ticker=symbol)
    items = fetch_statements(symbol, statement_type, fetcher=fetcher, period=period)
    created = 0
    existing = 0
    for item in items:
        period_end = parse_period_end(item)
        if period_end is None:
            continue
        _, was_created = Statement.objects.get_or_create(
            company=company,
            period_end=period_end,
            statement_type=statement_type,
            defaults={
                "fiscal_year": item.get("fiscal_year"),
                "fiscal_period": str(item.get("fiscal_period") or ""),
                "currency": str(item.get("reported_currency") or ""),
                "data": item,
            },
        )
        if was_created:
            created += 1
        else:
            existing += 1
    return created, existing


def common_periods(statements: Any) -> list[Any]:
    """Periodos con income+balance+cash completos, orden ascendente."""
    periods = set(statements.values_list("period_end", flat=True))
    return sorted(
        p
        for p in periods
        if statements.filter(period_end=p, statement_type="income").exists()
        and statements.filter(period_end=p, statement_type="balance").exists()
        and statements.filter(period_end=p, statement_type="cash").exists()
    )
