"""Purga del cementerio (Reapertura Táctica 2026-09-07): comando de un solo uso.

Aniquila las órdenes RESTING imposibles (LIMITs a 70-500% del mercado que el
subsuelo FV-3xATR fabricó): cancel en Alpaca + CANCELLED local. Idempotente
(404-tolerante) y con --dry-run para inspección previa.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.tactics.services import purge as purge_svc


class Command(BaseCommand):
    help = "Cancela las órdenes RESTING imposibles (Purga del Cementerio, idempotente)."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Lista lo que cancelaría sin tocar el broker ni la DB.",
        )

    def handle(self, *args, **options) -> None:
        stats = purge_svc.purge_resting_traps(dry_run=options["dry_run"])
        if options["dry_run"]:
            self.stdout.write(f"Purga [dry-run]: encontradas={stats['found']} — nada cancelado")
            return
        self.stdout.write(
            "Purga del cementerio: encontradas={found} canceladas={cancelled}".format(**stats)
        )
