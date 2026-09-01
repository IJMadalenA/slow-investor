"""Fase X: saneamiento de escala y divisa de las anclas intrínsecas.

Vía CLI del servicio sanitize_valuation_facts (vía única): purga anclas con
escala imposible (shares corruptos, mcap fuera de rango) y moneda local sin
conversión verificada. Un SystemEvent resumen como rastro inmutable.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.fundamentals.services.intrinsic import sanitize_valuation_facts


class Command(BaseCommand):
    help = "Purga anclas corruptas (escala/divisa) del corpus completo con resumen auditable."

    def add_arguments(self, parser):
        parser.add_argument(
            "--with-fmp-reference",
            action="store_true",
            help="Permite perfil FMP como referencia de mcap (individual, rate limit).",
        )

    def handle(self, *args, **options):
        stats = sanitize_valuation_facts(allow_profile_reference=options["with_fmp_reference"])
        self.stdout.write("=== SANEAMIENTO FASE X ===")
        self.stdout.write(
            f"checked={stats['checked']} · divisa purgadas={stats['currency_purged']} · "
            f"escala purgadas={stats['scale_purged']} · sanas={stats['sane']}"
        )
