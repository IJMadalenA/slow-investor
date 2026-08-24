"""Outcome tracking del Tribunal (Fase 40): medir veredictos contra el mercado.

Ejemplos:
  python manage.py score_verdicts              # horizonte default: 6 meses
  python manage.py score_verdicts --months 12  # tesis deep value larga
"""

from __future__ import annotations

from typing import IO, cast

from django.core.management.base import BaseCommand
from rich.console import Console
from rich.table import Table

from apps.core.utils.logs import restore_log_levels, silence_transport_logs
from apps.supply_chain.services import outcomes


class Command(BaseCommand):
    help = (
        "Mide los veredictos vencidos contra el mercado (alpha vs equal-weight "
        "del universo) y alerta misses por Telegram. Vía única con el endpoint "
        "n8n: run_daily_scoring."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--months",
            type=int,
            default=outcomes.DEFAULT_HORIZON_MONTHS,
            help="horizonte de madurez en meses (default 6)",
        )

    def handle(self, *args, **options):
        previous = silence_transport_logs()
        try:
            self._run(options)
        finally:
            restore_log_levels(previous)

    def _run(self, options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        result = outcomes.run_daily_scoring(horizon_months=options["months"])
        stats = result["stats"]
        console.print(
            f"[bold]Outcome tracking[/] (horizonte {options['months']} meses): "
            f"creados={stats['created']} medidos={stats['measured']} "
            f"inmedibles={stats['unmeasurable']} pendientes={stats['pending']}"
        )
        if result["message"]:
            console.print(result["message"])
            estado = "enviado" if result["alerted"] else "NO entregado (¿token Telegram?)"
            console.print(f"Alerta Telegram: {estado}")
        if stats["measured"]:
            table = Table(title="Scorecard rápido")
            for col in ("ÁMBITO", "N", "HITS", "HIT RATE", "ALPHA MEDIANO"):
                table.add_column(col, justify="right")
            card = outcomes.build_scorecard()
            table.add_row(
                "TOTAL",
                str(card["n"]),
                str(card["hits"]),
                f"{card['hit_rate_pct']}%" if card["hit_rate_pct"] is not None else "—",
                f"{card['median_alpha_pct']}%" if card["median_alpha_pct"] is not None else "—",
            )
            console.print(table)
