"""Autopsia de cierres (auditoría 2026-10-19): comando idempotente."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from apps.core.models import SystemEvent
from apps.tactics.models import TradeAutopsy
from apps.tactics.services.autopsy import run_autopsies


class Command(BaseCommand):
    help = "Autopsia de posiciones CLOSED (MAE/MFE + clasificación del SL)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--rebuild",
            action="store_true",
            help="Borra las autopsias y reclasifica el histórico (tras cambiar el criterio).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if options["rebuild"]:
            deleted, _ = TradeAutopsy.objects.all().delete()
            self.stdout.write(f"autopsias borradas: {deleted}")
        stats = run_autopsies()
        summary = f"autopsia de cierres: {stats['autopsiadas']} nuevas · " + " · ".join(
            f"{k}={v}" for k, v in sorted(stats["por_clase"].items())
        )
        SystemEvent.objects.create(kind=SystemEvent.Kind.TACTICS, message=summary, payload=stats)
        self.stdout.write(summary)
