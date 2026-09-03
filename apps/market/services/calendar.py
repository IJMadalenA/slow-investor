"""Calendario de eventos próximos (Fase 52.4): ex-dividendos y filings esperados.

Proyección determinista sobre historial local — SIEMPRE marcada como estimada:
- Ex-dividendo: mediana del hueco anual entre pagos; próximo = último ex_date +
  hueco. Empresas regulares aciertan; irregulares se desvían y así se avisa.
- Filing: ventana esperada del próximo informe — último 10-K +366d, último 10-Q
  +95d, tolerancia +/-14 días.

Universo = posiciones ACTIVE unido con watchlist (misma unión dedupe del
margin watcher).
"""

from __future__ import annotations

import statistics
from datetime import date, timedelta
from itertools import pairwise
from typing import Any


def _projected_ex_date(payments_dates: list[date]) -> tuple[date | None, float | None]:
    """Próximo ex-date proyectado + gap anual mediano en días.

     Guard <2 pagos: con un solo punto no hay gap que medir — statistics
    .median([]) revienta el PANORAMA completo (hallazgo F62, 500 en vivo con
     la watchlist post-sweep). Sin proyección posible → (None, None).
    """
    if len(payments_dates) < 2:
        return None, None
    ordered = sorted(payments_dates)
    gaps = [(later - earlier).days for earlier, later in pairwise(ordered) if later > earlier]
    if not gaps:
        # pagos con ex-dates idénticos: tampoco hay cadencia medible
        return None, None
    annual_gaps = [g for g in gaps if g >= 300] or gaps
    median_gap = statistics.median(annual_gaps)
    last = ordered[-1]
    projected = last + timedelta(days=round(median_gap))
    return projected, round(median_gap)


def _filing_window(last_filing_date: date | None, form_type: str) -> tuple[date | None, int]:
    """Fecha esperada del próximo filing + tolerancia en días."""
    step_days = 366 if form_type == "10-K" else 95
    if last_filing_date is None:
        return None, 14
    return last_filing_date + timedelta(days=step_days), 14


def upcoming_events(days_ahead: int = 45) -> dict[str, list[dict[str, Any]]]:
    """Eventos estimados dentro de la ventana para el universo vigilado."""
    from apps.core.services.margin_watch import build_watchlist
    from apps.filings.models import Company, Filing
    from apps.market.models import DividendPayment
    from apps.portfolio.models import Position

    watchlist = sorted(build_watchlist())
    today = date.today()
    horizon = today + timedelta(days=days_ahead)

    # C1: bulk-fetch — 4 queries FIJAS para cualquier tamaño de watchlist
    # (el N+1 con 220 empresas eran ~880 queries por carga de página).
    companies_by_ticker: dict[str, Company] = {
        c.ticker: c for c in Company.objects.filter(ticker__in=watchlist)
    }
    payments_by_ticker: dict[str, list[date]] = {}
    for ticker, ex_date in (
        DividendPayment.objects.filter(company__ticker__in=watchlist)
        .exclude(ex_date__isnull=True)
        .order_by("ex_date")
        .values_list("company__ticker", "ex_date")
    ):
        payments_by_ticker.setdefault(ticker, []).append(ex_date)
    latest_filing: dict[tuple[str, str], date] = {}
    for ticker, form_type, filing_date in (
        Filing.objects.filter(company__ticker__in=watchlist, form_type__in=("10-K", "10-Q"))
        .order_by("filing_date")
        .values_list("company__ticker", "form_type", "filing_date")
    ):
        latest_filing[(ticker, form_type)] = filing_date
    with_position: set[str] = set(
        Position.objects.filter(
            status=Position.Status.ACTIVE, company__ticker__in=watchlist
        ).values_list("company__ticker", flat=True)
    )

    dividends: list[dict[str, Any]] = []
    filings: list[dict[str, Any]] = []

    for symbol in watchlist:
        if symbol not in companies_by_ticker:
            continue

        payments_dates = payments_by_ticker.get(symbol, [])
        projected, gap = _projected_ex_date(payments_dates)
        if projected is not None and today <= projected <= horizon:
            dividends.append(
                {
                    "ticker": symbol,
                    "estimated_ex_date": str(projected),
                    "median_annual_gap_days": gap,
                    "last_actual_ex_date": str(max(payments_dates)),
                    "has_position": symbol in with_position,
                    "estimated": True,
                }
            )

        for form_type in ("10-K", "10-Q"):
            last_date = latest_filing.get((symbol, form_type))
            expected, tolerance = _filing_window(last_date, form_type)
            if (
                expected is not None
                and expected - timedelta(days=tolerance) <= horizon
                and expected >= today - timedelta(days=tolerance)
            ):
                filings.append(
                    {
                        "ticker": symbol,
                        "form_type": form_type,
                        "expected_window_start": str(expected - timedelta(days=tolerance)),
                        "expected_window_end": str(expected + timedelta(days=tolerance)),
                        "last_filing_date": str(last_date) if last_date else None,
                        "estimated": True,
                    }
                )

    dividends.sort(key=lambda e: e["estimated_ex_date"])
    filings.sort(key=lambda e: e["expected_window_start"])
    return {"dividends": dividends, "filings": filings}
