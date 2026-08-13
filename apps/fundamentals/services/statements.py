"""Ingestión de estados financieros XBRL vía openbb-sec (provider sec)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from openbb import obb

from apps.core.services.client import fetch_cached
from apps.core.services.json import to_json_safe
from apps.filings.models import Company
from apps.fundamentals.models import Statement

STATEMENT_TYPES = ("income", "balance", "cash")


def _obb_fetch(symbol: str, statement_type: str) -> Any:
    funcs = {
        "income": obb.equity.fundamental.income,  # ty: ignore
        "balance": obb.equity.fundamental.balance,  # ty: ignore
        "cash": obb.equity.fundamental.cash,  # ty: ignore
    }
    result = funcs[statement_type](symbol=symbol, provider="sec")
    return result.results if result is not None else None


def fetch_statements(
    ticker: str,
    statement_type: str,
    *,
    ttl: int = 3600,
    fetcher: Callable[[], Any] | None = None,
) -> list[dict[str, Any]]:
    symbol = ticker.upper()
    cache_key = f"openbb:sec:{statement_type}:{symbol}"
    raw = fetch_cached(cache_key, fetcher or (lambda: _obb_fetch(symbol, statement_type)), ttl=ttl)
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
) -> tuple[int, int]:
    """Upsert de statements por unique constraint. Devuelve (created, existing)."""
    symbol = ticker.upper().strip()
    company, _ = Company.objects.get_or_create(ticker=symbol)
    items = fetch_statements(symbol, statement_type, fetcher=fetcher)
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
