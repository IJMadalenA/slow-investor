"""Alertas diarias proactivas (F54).

Ejemplos:
  python manage.py daily_alerts             # 7 días de horizonte, BUY stale 30d
  python manage.py daily_alerts --days 14   # ventana más amplia
"""

from __future__ import annotations

from typing import IO, cast

from django.core.management.base import BaseCommand
from rich.console import Console

from apps.core.services import daily_alerts as svc
from apps.core.utils.logs import restore_log_levels, silence_transport_logs


class Command(BaseCommand):
    help = (
        "Ex-dividendos de posiciones activas, ventanas de resultados próximas y "
        "veredictos BUY caducados → Telegram. Vía única con el endpoint n8n: "
        "run_daily_alerts."
    )

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=svc.ALERT_DAYS_AHEAD)
        parser.add_argument("--stale-days", type=int, default=svc.STALE_BUY_DAYS)

    def handle(self, *args, **options):
        previous = silence_transport_logs()
        try:
            self._run(options)
        finally:
            restore_log_levels(previous)

    def _run(self, options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        result = svc.run_daily_alerts(days_ahead=options["days"], stale_days=options["stale_days"])
        console.print(
            f"[bold]Alertas diarias[/] ({options['days']}d horizonte · "
            f"BUY stale {options['stale_days']}d): "
            f"ex-div={len(result['dividends'])} resultados={len(result['filings'])} "
            f"stale={len(result['stale_buys'])}"
        )
        if result["message"]:
            console.print(result["message"])
            estado = "enviado" if result["alerted"] else "NO entregado (¿token Telegram?)"
            console.print(f"Telegram: {estado}")
        else:
            console.print("Nada que alertar hoy.")
