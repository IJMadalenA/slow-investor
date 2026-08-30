"""Anclaje intrínseco (Fase 59): facts + fair_value para el universo vigilado."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.fundamentals.services.intrinsic import run_anchor_ingestion


class Command(BaseCommand):
    help = (
        "Calcula el ancla de valor intrínseco (DCF + Graham) para las empresas "
        "en vigilancia. Idempotente: cero red para anclas vigentes."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--limit", type=int, default=25)
        parser.add_argument("--force", action="store_true")

    def handle(self, *args, **options) -> None:
        stats = run_anchor_ingestion(limit=options["limit"], force=options["force"])
        self.stdout.write(
            "Anclas: computadas={computed} saltadas={skipped} "
            "fallidas={failed} ingestadas={ingested}".format(**stats)
        )
