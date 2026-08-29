"""Monitor de prudencia (Fase 57, Bloque B): inflexiones XBRL + salud del
scorecard, consolidados en un solo informe Telegram. Propone; no gobierna.
"""

from __future__ import annotations

from typing import IO, cast

from django.core.management.base import BaseCommand
from rich.console import Console

from apps.supply_chain.services.inflections import run_prudence_monitor


class Command(BaseCommand):
    help = (
        "Audita inflexiones fundamentales (XBRL) y la salud del scorecard; "
        "consolida propuestas no vinculantes y las envía por Telegram."
    )

    def handle(self, *args, **options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        result = run_prudence_monitor()
        console.print(
            f"[bold]Prudencia[/]: inflexiones={len(result['inflections'])} "
            f"precisión={len(result['scorecard'])} alerted={result['alerted']}"
        )
        if result["message"]:
            console.print(result["message"])
