"""Fase 33: ingesta offline del mapa de entidades SEC (ticker -> cik/name/exchange).

Ejemplos:
  python manage.py fetch_sec_tickers
  python manage.py fetch_sec_tickers --create-missing
"""

from __future__ import annotations

from typing import IO, cast

from django.core.management.base import BaseCommand, CommandError
from rich.console import Console

from apps.filings.services.sec_tickers import fetch_entity_map, sync_companies


class Command(BaseCommand):
    help = "Descarga company_tickers_exchange.json de SEC y rellena metadatos de Company."

    def add_arguments(self, parser):
        parser.add_argument(
            "--create-missing",
            action="store_true",
            help="crea filas Company para tickers del mapa aún no ingeridos (universo completo)",
        )

    def handle(self, *args, **options):
        console = Console(file=cast(IO[str], self.stdout))
        try:
            entities = fetch_entity_map()
        except Exception as exc:
            raise CommandError(f"mapa de entidades SEC inaccesible: {exc}") from exc
        updated, created = sync_companies(entities, create_missing=options["create_missing"])
        console.print(f"Mapa SEC: {len(entities)} entidades")
        console.print(f"Empresas actualizadas: {updated}")
        if options["create_missing"]:
            console.print(f"Empresas creadas: {created}")
