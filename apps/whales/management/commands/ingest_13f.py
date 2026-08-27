"""Ingesta 13F de superinversores (F56.b).

Uso:
  python manage.py ingest_13f                        # ALL, 2 trimestres
  python manage.py ingest_13f --filer=Berkshire
  python manage.py ingest_13f --filer=0001067983 --quarters=4
  python manage.py ingest_13f --sleep=0.5

--filer acepta 'ALL', un CIK (con o sin padding) o un fragmento de nombre.
Rate limit de la SEC: --sleep entre filers (0.2s) + User-Agent de la casa.
"""

from __future__ import annotations

import time

from django.core.management.base import BaseCommand, CommandError

from apps.whales.models import Filer13FHolding, WatchedFiler
from apps.whales.services.ingest_13f import ingest_filer


class Command(BaseCommand):
    help = "Ingesta 13F-HR de los superinversores vigilados (F56.b)."

    def add_arguments(self, parser):
        parser.add_argument("--filer", default="ALL", help="ALL, CIK o fragmento de nombre")
        parser.add_argument("--quarters", type=int, default=2, help="trimestres por filer")
        parser.add_argument("--sleep", type=float, default=0.2, help="pausa entre filers (SEC)")

    def handle(self, *args, **options):
        filer_arg = options["filer"].strip()
        quarters = max(1, min(options["quarters"], 8))
        sleep_s = max(0.0, options["sleep"])

        if filer_arg.upper() == "ALL":
            filers = WatchedFiler.objects.filter(kind=WatchedFiler.KIND_SUPERINVESTOR, active=True)
        elif filer_arg.isdigit():
            filers = WatchedFiler.objects.filter(cik=filer_arg.zfill(10))
        else:
            filers = WatchedFiler.objects.filter(name__icontains=filer_arg)

        if not filers:
            raise CommandError(f"ningún filer coincide con {filer_arg!r}")

        self.stdout.write(f"filers a procesar: {filers.count()}")
        grand = {"created": 0, "updated": 0}
        for index, filer in enumerate(filers, start=1):
            result = ingest_filer(filer, quarters=quarters)
            for key in grand:
                grand[key] += result[key]
            holdings = Filer13FHolding.objects.filter(
                filer=filer
            ).count()  # ty no resuelve reverse FK
            self.stdout.write(
                f"[OK] {filer.name}: {result['created']}+{result['updated']} "
                f"· {holdings} posiciones totales"
            )
            if index < filers.count() and sleep_s:
                time.sleep(sleep_s)

        self.stdout.write(
            self.style.SUCCESS(
                f"resumen: {grand['created']} creadas · {grand['updated']} actualizadas"
            )
        )
