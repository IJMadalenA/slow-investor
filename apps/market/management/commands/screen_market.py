"""Motor de Descubrimiento (F32): batida cuantitativa del mercado estadounidense.

Ejemplos:
  python manage.py screen_market
  python manage.py screen_market --limit 200
"""

from __future__ import annotations

from typing import IO, cast

from django.core.management.base import BaseCommand, CommandError
from rich.console import Console
from rich.table import Table

from apps.core.utils.logs import restore_log_levels, silence_transport_logs
from apps.core.utils.universe import read_tickers
from apps.market.services import screener as svc
from apps.market.services.screener import enrich_metrics, screen_from_universe, screen_market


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
        parser.add_argument(
            "--universe-file",
            type=str,
            default=None,
            help=(
                "plan B (tier FMP sin screener): archivo CSV/TXT con tickers; "
                "los filtros se aplican vía key-metrics-ttm per ticker"
            ),
        )

    def handle(self, *args, **options):
        previous = silence_transport_logs()
        try:
            self._run(options)
        finally:
            restore_log_levels(previous)

    def _run(self, options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        limit = options["limit"]
        universe_file = options["universe_file"]

        if universe_file:
            tickers = read_tickers(universe_file)
            universe_size = len(tickers)
            console.print(f"Universo local: {len(tickers)} tickers de {universe_file}")
            rows = screen_from_universe(tickers)
        else:
            try:
                rows = screen_market(limit=limit)
            except svc.ScreenerUnavailableError as exc:
                raise CommandError(str(exc)) from exc
            universe_size = limit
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
        console.print(f"Universo: {universe_size} → Supervivientes: {len(rows)}")
