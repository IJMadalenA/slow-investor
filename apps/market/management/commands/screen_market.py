"""Motor de Descubrimiento (F32): batida cuantitativa del mercado estadounidense.

Ejemplos:
  python manage.py screen_market
  python manage.py screen_market --limit 200
"""

from __future__ import annotations

import logging
from typing import IO, cast

from django.core.management.base import BaseCommand
from rich.console import Console
from rich.table import Table

from apps.market.services.screener import enrich_metrics, screen_market

_NOISY_LOGGERS = (
    "httpx",
    "httpcore",
    "urllib3",
    "openbb",
    "openbb_core",
    "asyncio",
    "apps.core.services.client",
    "apps.filings.services.profile",
    "apps.filings.services.ingestion",
)


def _silence_transport_logs() -> dict[str, int]:
    previous: dict[str, int] = {}
    for name in _NOISY_LOGGERS:
        lg = logging.getLogger(name)
        previous[name] = lg.level
        lg.setLevel(logging.CRITICAL)
    return previous


def _restore_log_levels(previous: dict[str, int]) -> None:
    for name, level in previous.items():
        logging.getLogger(name).setLevel(level)


def _fmt_billions(value: float | None) -> str:
    if value is None:
        return "—"
    return f"${value / 1e9:.1f}B"


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.1f}%"


def _fmt_ratio(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}"


class Command(BaseCommand):
    help = "Barre el mercado (FMP screener) en busca de joyas: FCF alto, deuda baja, crecimiento."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit", type=int, default=100, help="tamaño del universo del screener (default 100)"
        )

    def handle(self, *args, **options):
        previous = _silence_transport_logs()
        try:
            self._run(options)
        finally:
            _restore_log_levels(previous)

    def _run(self, options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        limit = options["limit"]

        rows = screen_market(limit=limit)
        if not rows:
            console.print(
                "[yellow]Sin supervivientes: relaja filtros o revisa el tier de FMP.[/yellow]"
            )
            return

        tickers = [row["symbol"] for row in rows if row.get("symbol")]
        metrics_by_ticker = enrich_metrics(tickers)

        table = Table(title="JOYAS OCULTAS (FCF Yield > 8% · D/E < 1 · Growth > 10% · Gross > 30%)")
        for col in (
            "TICKER",
            "MarketCap",
            "FCF Yield",
            "Debt/Equity",
            "Gross Margin",
            "Rev Growth (YoY)",
        ):
            table.add_column(col, justify="right" if col != "TICKER" else "left")
        for row in rows:
            symbol = row.get("symbol", "")
            metrics = metrics_by_ticker.get(symbol, {})
            table.add_row(
                symbol,
                _fmt_billions(row.get("marketCap") or metrics.get("marketCapTTM")),
                _fmt_pct(metrics.get("fcfYieldTTM")),
                _fmt_ratio(metrics.get("debtToEquityTTM")),
                _fmt_pct(metrics.get("grossProfitMarginTTM")),
                _fmt_pct(metrics.get("revenueGrowthTTMYoy")),
            )
        console.print(table)
        console.print(f"Universo: {limit} → Supervivientes: {len(rows)}")
