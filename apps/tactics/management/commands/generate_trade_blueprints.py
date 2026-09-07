"""Corrida del motor de ejecución táctica (Fase 58). Vía única de generación."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.tactics.services import blueprint as blueprint_svc


class Command(BaseCommand):
    help = "Genera TradeBlueprints para veredictos BUY vigentes (Risk-First, idempotente)."

    def handle(self, *args, **options) -> None:
        stats = blueprint_svc.run_blueprint_engine()
        self.stdout.write(
            "Tactics: generados={generated} reposos={resting} abortados={aborted} "
            "omitidos={skipped} obsoletos={stale}".format(**stats)
        )
