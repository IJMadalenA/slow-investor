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
        parser.add_argument("--cap", type=int, default=300, help="máximo de empresas")

    def handle(self, *args: Any, **options: Any) -> None:
        years = max(1, int(options["years"]))
        cap = max(1, int(options["cap"]))
        start = date.today() - timedelta(days=365 * years + 5)
        companies = (
            Company.objects.exclude(ticker="")
            .order_by("-updated_at")
            .values_list("ticker", flat=True)[:cap]
        )
        done = failed = 0
        for ticker in companies:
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
