"""Backfill de series macro del H5 + gate de potencia (Fase 0).

Uso:
  python manage.py backfill_market_series --years 3
  python manage.py backfill_market_series --report   # cobertura sin descargar
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from apps.market.services import market_series


class Command(BaseCommand):
    help = "Descarga series macro (SPY..^VIX3M) y reporta la cobertura del H5."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--years", type=int, default=3)
        parser.add_argument(
            "--symbols",
            default="",
            help="Lista separada por comas; por defecto las 8 del H5.",
        )
        parser.add_argument(
            "--report",
            action="store_true",
            help="No descarga: solo calcula la cobertura con lo ya ingerido.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not options["report"]:
            symbols = (
                tuple(s.strip() for s in options["symbols"].split(",") if s.strip())
                or market_series.SERIES
            )
            stats = market_series.backfill(symbols, years=options["years"])
            self.stdout.write(
                f"backfill {stats['start']} .. {stats['end']}: {stats['created']} filas nuevas"
            )
            for symbol, row in stats["symbols"].items():
                self.stdout.write(
                    f"  {symbol:<7} {row['rows']:>5} leídas · {row['created']:>5} nuevas "
                    f"· {row['first']} .. {row['last']}"
                )
            for error in stats["errors"]:
                self.stderr.write(f"  ERROR {error}")

        report = market_series.coverage()
        self.stdout.write(market_series.format_coverage(report))
        if not report["gate"]["passes"]:
            self.stderr.write(
                "GATE FALLA: no se escribe la Fase 1 (features) hasta tener "
                f"{report['gate']['min_trades']} trades y {report['gate']['min_dates']} fechas."
            )
