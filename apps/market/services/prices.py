"""Precios históricos vía openbb-fmp, con cache y persistencia idempotente."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from openbb import obb
from openbb_core.provider.utils.errors import UnauthorizedError
from pydantic import SecretStr

from apps.core.services.client import fetch_cached
from apps.core.services.json import to_json_safe
from apps.filings.models import Company
from apps.market.models import DailyPrice

logger = logging.getLogger(__name__)

# ponytail: sleep mitiga el rate-limit POR MINUTO de FMP; el cap diario
# (250 llamadas free tier) lo absorbe el fallback cboe ya existente.
FMP_REQUEST_DELAY = 1.5


def _ensure_fmp_credentials() -> bool:
    from django.conf import settings

    key = settings.FMP_API_KEY
    if not key:
        return False
    if obb.user.credentials.fmp_api_key is None:  # ty: ignore[unresolved-attribute]
        obb.user.credentials.fmp_api_key = SecretStr(key)  # ty: ignore[unresolved-attribute]  # type: ignore[assignment]
    return True


def _obb_fetch(symbol: str, start_date: str, end_date: str) -> Any:
    _ensure_fmp_credentials()
    time.sleep(FMP_REQUEST_DELAY)
    try:
        result = obb.equity.price.historical(  # ty: ignore
            symbol=symbol, start_date=start_date, end_date=end_date, provider="fmp"
        )
    except UnauthorizedError:
        # ponytail: fallback cboe (gratis, sin key) para símbolos fuera del free tier de FMP.
        logger.warning("FMP 402 for %s, falling back to cboe (delayed data)", symbol)
        result = obb.equity.price.historical(  # ty: ignore
            symbol=symbol, start_date=start_date, end_date=end_date, provider="cboe"
        )
    return result.results if result is not None else None


def fetch_historical(
    ticker: str,
    *,
    start_date: str,
    end_date: str,
    ttl: int = 21600,
    fetcher: Callable[[], Any] | None = None,
) -> list[dict[str, Any]]:
    symbol = ticker.upper()
    cache_key = f"openbb:prices:historical:{symbol}:{start_date}:{end_date}"
    raw = fetch_cached(
        cache_key, fetcher or (lambda: _obb_fetch(symbol, start_date, end_date)), ttl=ttl
    )
    return [to_json_safe(dict(item)) for item in raw] if raw else []


def parse_trade_date(item: dict[str, Any]) -> date | None:
    value = item.get("date")
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def ingest_prices(
    ticker: str,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    fetcher: Callable[[], Any] | None = None,
) -> tuple[int, int]:
    """Upsert de precios diarios por unique constraint. Devuelve (created, updated)."""
    symbol = ticker.upper().strip()
    end = end_date or date.today()
    start = start_date or end - timedelta(days=366)
    company, _ = Company.objects.get_or_create(ticker=symbol)
    items = fetch_historical(
        symbol, start_date=start.isoformat(), end_date=end.isoformat(), fetcher=fetcher
    )
    created = 0
    updated = 0
    for item in items:
        trade_date = parse_trade_date(item)
        if trade_date is None:
            continue
        _, was_created = DailyPrice.objects.update_or_create(
            company=company,
            trade_date=trade_date,
            defaults={
                "open": item.get("open"),
                "high": item.get("high"),
                "low": item.get("low"),
                "close": item.get("close"),
                "volume": item.get("volume"),
            },
        )
        if was_created:
            created += 1
        else:
            updated += 1
    return created, updated


def latest_price(ticker: str) -> DailyPrice | None:
    return DailyPrice.objects.filter(company__ticker=ticker.upper()).order_by("-trade_date").first()
