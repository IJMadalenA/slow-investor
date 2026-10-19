"""Backfill one-off de precios OHLCV (auditoría 2026-10-19).

Kronos-base pide contexto largo (lookback hasta 512 velas); la DB solo tenía
~1 año. Este comando rellena N años por empresa con el MISMO pipeline de
siempre (yfinance/openbb), idempotente por unique constraint.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from django.core.management.base import BaseCommand

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.market.services.prices import ingest_prices


class Command(BaseCommand):
    help = "Backfill idempotente de precios diarios para los últimos N años."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--years", type=int, default=3)
        parser.add_argument("--cap", type=int, default=3000, help="máximo de empresas")
        parser.add_argument("--min-bars", type=int, default=400)

    def handle(self, *args: Any, **options: Any) -> None:
        from django.db.models import Count

        years = max(1, int(options["years"]))
        cap = max(1, int(options["cap"]))
        min_bars = max(1, int(options["min_bars"]))
        start = date.today() - timedelta(days=365 * years + 5)
        # TARGETING por déficit (auditoría): las empresas con historia corta son
        # las que el sweep evaluó una vez y jamás refrescó — ordenar por
        # updated_at las ignoraba para siempre.
        companies = (
            Company.objects.exclude(ticker="")
            .annotate(bars=Count("daily_prices"))
            .filter(bars__lt=min_bars)
            .order_by("-bars")[:cap]
        )
        tickers = [t for t in companies.values_list("ticker", flat=True) if t]
        done = failed = 0
        for ticker in tickers:
            try:
                ingest_prices(ticker, start_date=start)
                done += 1
            except Exception as exc:  # por ticker: uno roto no corta el backfill
                failed += 1
                self.stderr.write(f"{ticker}: {exc}"[:160])
        summary = f"backfill precios {years}y: {done} ok · {failed} fallos (cap {cap})"
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.SCORE,
            message=summary,
            payload={"years": years, "done": done, "failed": failed, "cap": cap},
        )
        self.stdout.write(summary)
