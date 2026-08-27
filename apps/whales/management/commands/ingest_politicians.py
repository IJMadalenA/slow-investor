"""Ingesta de transacciones del Congreso (F56.c) vía Capitol Trades.

Uso:
  python manage.py ingest_politicians                      # ventana 90d, todos
  python manage.py ingest_politicians --days 30
  python manage.py ingest_politicians --politician=Pelosi  # resumen filtrado

La ingesta SIEMPRE trae la ventana completa (--politician solo filtra el
resumen impreso). Sin CAPITOL_TRADES_API_KEY → aviso y salida limpia.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.whales.services.ingest_politicians import ingest_politicians


class Command(BaseCommand):
    help = "Ingesta de transacciones del STOCK Act vía Capitol Trades (F56.c)."

    def add_arguments(self, parser):
        parser.add_argument("--politician", default="ALL", help="ALL o fragmento de nombre")
        parser.add_argument("--days", type=int, default=90, help="ventana de transacciones (días)")

    def handle(self, *args, **options):
        fragment = options["politician"].strip()
        days = max(1, min(options["days"], 365))

        result = ingest_politicians(days=days)

        if result["status"] == "skipped_no_key":
            self.stdout.write(
                self.style.WARNING(
                    "CAPITOL_TRADES_API_KEY no configurada — nada que hacer. "
                    "Pide la clave gratuita en capitoltrades.com/api y añádela al .env."
                )
            )
            return

        self.stdout.write(
            f"window {days}d · fetched {result['fetched']} · "
            f"ingested {result['ingested']} · updated {result['updated']} · "
            f"unknown {result['unknown_politicians']}"
        )

        if fragment.upper() != "ALL":
            from apps.whales.models import FilerTransaction

            rows = FilerTransaction.objects.filter(filer__name__icontains=fragment)[:10]
            if not rows:
                self.stdout.write(f"sin transacciones para {fragment!r}")
            for row in rows:
                self.stdout.write(
                    f"  {row.tx_date} · {row.side:4} {row.ticker:6} "
                    f"{row.amount_range} ({row.filer.name})"
                )

        self.stdout.write(
            self.style.SUCCESS(
                f"resumen: estado={result['status']} · ingested={result['ingested']}"
            )
        )
