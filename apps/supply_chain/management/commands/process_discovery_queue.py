"""Worker de descubrimiento (Fase 57, Bloque C): despierta al Tribunal para la
DiscoveryQueue con techo rígido de volumen. Calidad extrema sobre cantidad.
"""

from __future__ import annotations

from typing import IO, cast

from django.core.management.base import BaseCommand
from rich.console import Console

from apps.supply_chain.services import discovery


class Command(BaseCommand):
    help = "Evalúa hasta 5 candidatos PENDING de la DiscoveryQueue con el Tribunal MAGI."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--limit",
            type=int,
            default=discovery.DISCOVERY_WEEKLY_CAP,
            help="Máximo de evaluaciones en esta corrida (cap duro: 5).",
        )

    def handle(self, *args, **options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        result = discovery.process_discovery_queue(limit=int(options["limit"]))
        console.print(
            f"[bold]Discovery queue[/]: evaluados={len(result['evaluated'])} "
            f"rechazados={len(result['rejected'])} alerted={result['alerted']}"
        )
        if result["message"]:
            console.print(result["message"])
