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

from apps.core.services.client import RATE_LIMIT_DELAYS, UpstreamError, cascade, fetch_cached
from apps.core.services.json import to_json_safe
from apps.filings.models import Company
from apps.fundamentals.models import Statement

logger = logging.getLogger(__name__)

STATEMENT_TYPES = ("income", "balance", "cash")

# Fase 37.2 (doctrina BUDA): shares declarados por debajo de este suelo son
# unidades corruptas (reportados en miles/millones). Se rechaza la ingesta
# COMPLETA del statement: prohibido auto-escalar o adivinar multiplicadores.
MIN_PLAUSIBLE_SHARES = 100_000


class CorruptStatementError(Exception):
    """Statement con métricas estructuralmente imposibles (shares mal escalados)."""


def _implausible_shares(item: dict[str, Any]) -> float | None:
    """Devuelve el valor corrupto si las shares presentes son implausibles."""
    for field in ("weighted_ave_diluted_shares_os", "weighted_ave_basic_shares_os"):
        value = item.get(field)
        if isinstance(value, (int, float)) and 0 < float(value) < MIN_PLAUSIBLE_SHARES:
            return float(value)
    return None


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
        time.sleep(RATE_LIMIT_DELAYS["fmp"])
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
        logger.warning("SEC data incomplete for %s (%s), trying FMP", symbol, statement_type)
        # ponytail: solo SEC y FMP exponen income/balance/cash en openbb 4.7
        # (tiingo/alpha_vantage tienen únicamente precios). Si se necesita un
        # tercer eslabón de fundamentals, intrinio es el único proveedor real.
        providers: list[tuple[str, Callable[[], list[dict[str, Any]]]]] = [
            (
                "fmp",
                lambda: [_map_fmp(i) for i in _fetch_from_provider(symbol, statement_type, "fmp")],
            )
        ]
        try:
            alt_items = cascade(providers, log_label=f"statements {symbol} {statement_type}")
        except UpstreamError:
            logger.error("FMP unavailable for %s (%s), keeping SEC data", symbol, statement_type)
            alt_items = []
        if not _is_incomplete(alt_items, statement_type):
            return alt_items
        if alt_items:
            logger.error(
                "FMP data also incomplete for %s (%s), keeping SEC data",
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
        corrupt = _implausible_shares(item)
        if corrupt is not None:
            raise CorruptStatementError(
                f"{symbol} {statement_type}: shares implausibles ({corrupt:.0f}) — "
                "unidades mal escaladas; ingesta abortada"
            )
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


def latest_statement_data(company_id: Any, statement_type: str) -> dict[str, Any] | None:
    """Data del último statement FY de un tipo, sin exigir periodo común.

    Versión per-type (values_list ligero) usada por valuation y fair_value;
    distinta de latest_annual_statements, que exige periodo común.
    """
    row = (
        Statement.objects.filter(
            company_id=company_id, statement_type=statement_type, fiscal_period="FY"
        )
        .order_by("-period_end")
        .values_list("data", flat=True)
        .first()
    )
    return row


def latest_annual_statements(
    company_id: Any,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Data dicts del último periodo anual común (income, balance, cash).

    (None, None, None) si no hay ningún periodo con los 3 statements.
    """
    statements = Statement.objects.filter(company_id=company_id, fiscal_period="FY")
    common = common_periods(statements)
    if not common:
        return None, None, None
    period_end = common[-1]
    income = statements.get(period_end=period_end, statement_type="income")
    balance = statements.get(period_end=period_end, statement_type="balance")
    cash = statements.get(period_end=period_end, statement_type="cash")
    return income.data, balance.data, cash.data
