"""Portfolio Monitor (F30.A): tribunal sobre la watchlist + alertas Telegram.

Ejemplos:
  python manage.py monitor
  python manage.py monitor --model qwen/qwen3-30b-a3b

Por cada ticker: ingesta idempotente, tribunal completo (5 roles LLM),
sentimiento FinBERT vigente y banderas. Alerta Telegram si el veredicto es
SELL/TOXIC o si el sentimiento es extremo (<= -0.5, divergencia mediática).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import IO, cast

from django.core.management.base import BaseCommand
from rich.console import Console
from rich.table import Table
from rich.text import Text

from apps.supply_chain.management.commands.calibrate_tribunal import ensure_data
from apps.supply_chain.services.tribunal import run_tribunal

WATCHLIST_PATH = Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "watchlist.json"

SELL_LEVELS = {"SELL", "TOXIC"}
SENTIMENT_PANIC = -0.5

_NOISY_LOGGERS = (
    "httpx",
    "httpcore",
    "urllib3",
    "openbb",
    "openbb_core",
    "asyncio",
    "apps.core.services.client",
    "apps.market.services.prices",
    "apps.fundamentals.services.statements",
    "apps.filings.services.profile",
    "apps.filings.services.ingestion",
    "apps.supply_chain.management.commands.calibrate_tribunal",
)


def _silence_transport_logs() -> dict[str, int]:
    """Silencia loggers ruidosos y devuelve sus niveles previos (restaurables)."""
    previous: dict[str, int] = {}
    for name in _NOISY_LOGGERS:
        lg = logging.getLogger(name)
        previous[name] = lg.level
        lg.setLevel(logging.ERROR)
    return previous


def _restore_log_levels(previous: dict[str, int]) -> None:
    for name, level in previous.items():
        logging.getLogger(name).setLevel(level)


def _load_watchlist() -> list[str]:
    data = json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
    return list(data["tickers"])


def _alert_text(
    ticker: str,
    name: str,
    verdict: str,
    rationale: str,
    sentiment_score: float | None,
    sentiment_polarity: str,
    reason: str,
) -> str:
    sent_line = (
        f"FinBERT: {sentiment_score:+.2f} [{sentiment_polarity}]"
        if sentiment_score is not None
        else "FinBERT: sin datos"
    )
    return (
        f"⚠️ PORTFOLIO ALERT — {ticker} ({name})\n"
        f"VEREDICTO: {verdict}\n"
        f"RATIONALE: {rationale}\n"
        f"{sent_line}\n"
        f"Motivo: {reason}"
    )


class Command(BaseCommand):
    help = (
        "Monitoriza la watchlist: tribunal + radar, con alertas Telegram "
        "en SELL/TOXIC o pánico extremo."
    )

    def add_arguments(self, parser):
        parser.add_argument("--model", type=str, default=None, help="override del modelo LLM")

    def handle(self, *args, **options):
        previous = _silence_transport_logs()
        try:
            self._run(options)
        finally:
            _restore_log_levels(previous)

    def _run(self, options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        from apps.core.services.alerts import send_telegram_alert
        from apps.filings.models import Company
        from apps.nlp.models import CompanySentiment

        alerts_sent = 0
        rows = []
        for symbol in _load_watchlist():
            console.print(Text(f"Evaluando {symbol}...", style="bold"))
            errors = ensure_data(symbol)
            if errors:
                rows.append([symbol, "SKIP", "—", f"ingesta: {errors[0][:40]}"])
                console.print(Text(f"  SKIP {symbol}: {errors[0][:80]}", style="dim"))
                continue
            try:
                result = run_tribunal(symbol, model=options["model"])
            except Exception as exc:
                rows.append([symbol, "ERROR", "—", str(exc)[:40]])
                console.print(Text(f"  ERROR {symbol}: {str(exc)[:80]}", style="red"))
                continue
            company = Company.objects.filter(ticker=symbol).first()
            name = company.name if company else symbol
            sentiment = CompanySentiment.objects.filter(company=company).first()
            score = sentiment.sentiment_score if sentiment else None
            polarity = sentiment.polarity if sentiment else "—"

            reason = ""
            if result.verdict in SELL_LEVELS:
                reason = f"veredicto {result.verdict}"
            elif score is not None and score <= SENTIMENT_PANIC:
                reason = "divergencia de sentimiento extremo"
            if reason:
                text = _alert_text(
                    symbol, name, result.verdict, result.rationale, score, polarity, reason
                )
                delivered = send_telegram_alert(text)
                alerts_sent += 1 if delivered else 0
                console.print(
                    Text(
                        f"  ALERTA {reason} → Telegram {'✓' if delivered else '✗ (sin token?)'}",
                        style="red" if delivered else "dim",
                    )
                )
            rows.append(
                [
                    symbol,
                    result.verdict,
                    f"{score:+.2f} [{polarity}]" if score is not None else "—",
                    reason or "—",
                ]
            )

        console.print()
        table = Table(title="PORTFOLIO MONITOR", show_header=True)
        for col in ("TICKER", "VEREDICTO", "SENTIMIENTO", "ALERTA"):
            table.add_column(col)
        for row in rows:
            table.add_row(*row)
        console.print(table)
        console.print(Text(f"Alertas entregadas: {alerts_sent}", style="bold"))
