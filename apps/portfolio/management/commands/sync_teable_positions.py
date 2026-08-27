"""Sync Teable → portfolio_position (F54.quater).

Ejemplos:
  python manage.py sync_teable_positions
"""

from __future__ import annotations

from django.core.management.base import BaseCommand
from rich.console import Console

from apps.core.utils.logs import restore_log_levels, silence_transport_logs
from apps.portfolio.services import teable_sync


class Command(BaseCommand):
    help = (
        "Importa los trades registrados en la tabla Teable 'Positions' al modelo "
        "Position (upsert por ticker+fecha). Vía única con el endpoint n8n."
    )

    def handle(self, *args, **options):
        previous = silence_transport_logs()
        try:
            self._run()
        finally:
            restore_log_levels(previous)

    def _run(self) -> None:
        console = Console()
        result = teable_sync.sync_positions_from_teable()
        if not result.get("ok"):
            console.print(f"[red]ERR // {result.get('error')}[/]")
            return
        console.print(
            f"[bold]Sync Teable → cartera[/]: creadas={result['created']} "
            f"actualizadas={result['updated']} descartadas={result['skipped']}"
        )
        for detail in result.get("skipped_detail", []):
            console.print(f"  ⚠ {detail}")
