"""Calendario de earnings y ventana de blackout.

yfinance entrega fechas pasadas y futuras; FMP histórico exige plan premium.
Sin evento conocido se cae al proxy de Filing (10-Q/10-K), que se documenta
como aproximación.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from apps.filings.models import Company, Filing
from apps.market.models import EarningsEvent


def _fetch_yf(ticker: str) -> list[dict[str, Any]]:
    import yfinance as yf

    frame = yf.Ticker(ticker.upper()).earnings_dates
    if frame is None or frame.empty:
        return []
    out: list[dict[str, Any]] = []
    for index in frame.index:
        report_date = index.date() if hasattr(index, "date") else index
        timing = index.strftime("%H:%M") if hasattr(index, "strftime") else ""
        out.append({"report_date": report_date, "timing": timing})
    return out


def ingest_earnings(
    ticker: str, *, fetcher: Callable[[], list[dict[str, Any]]] | None = None
) -> int:
    symbol = ticker.upper().strip()
    company, _ = Company.objects.get_or_create(ticker=symbol)
    rows = (fetcher or (lambda: _fetch_yf(symbol)))()
    count = 0
    for row in rows:
        report_date = row.get("report_date")
        if not isinstance(report_date, date):
            continue
        EarningsEvent.objects.update_or_create(
            company=company,
            report_date=report_date,
            defaults={"timing": str(row.get("timing") or ""), "source": "yfinance"},
        )
        count += 1
    return count


def filing_blackout(company: Company, as_of: date) -> bool:
    """Fallback: última presentación 10-Q/10-K y su aniversario +91d."""
    last = (
        Filing.objects.filter(
            company=company,
            form_type__in=("10-Q", "10-K"),
            filing_date__lte=as_of,
        )
        .order_by("-filing_date")
        .values_list("filing_date", flat=True)
        .first()
    )
    if last is None:
        return False
    return abs((as_of - last).days) <= 7 or abs((as_of - (last + timedelta(days=91))).days) <= 7


def earnings_blackout(company: Company, as_of: date, days: int = 7) -> bool:
    """True si as_of cae en la ventana de earnings (calendario o proxy)."""
    if EarningsEvent.objects.filter(
        company=company,
        report_date__range=(as_of - timedelta(days=days), as_of + timedelta(days=days)),
    ).exists():
        return True
    return filing_blackout(company, as_of)
