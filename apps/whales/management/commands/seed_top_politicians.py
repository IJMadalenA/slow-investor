"""Seed del roster político por actividad real (F56.e.1).

Descarga el widget de políticos de la web de Capitol Trades (curl_cffi,
impersonación chrome124), rankea por countTrades histórico y siembra el top
--percent (15% ≈ 32 de 213). Upser idempotente con external_id=politicianId
desde el seed (mejor que el matching por nombre posterior). Los filers del
seed curado original permanecen aunque no estén en el top.

Uso:
  python manage.py seed_top_politicians                # top 15%
  python manage.py seed_top_politicians --percent 25
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.whales.models import WatchedFiler
from apps.whales.services.scrapers.capitol_trades import top_politicians


class Command(BaseCommand):
    help = "Siembra el top de legisladores por actividad real (F56.e.1)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--percent", type=int, default=15, help="porcentaje del total a sembrar (1-100)"
        )

    def handle(self, *args, **options):
        percent = max(1, min(options["percent"], 100))
        top = top_politicians(percent=percent)
        if not top:
            self.stdout.write(
                self.style.WARNING(
                    "widget de políticos no disponible (bloqueada o vacía) — nada que sembrar"
                )
            )
            return

        created = existing = 0
        for politician in top:
            # Adopción por nombre primero: el seed 0005 ya creó filers por
            # nombre y cik=NULL es legalmente duplicable en Postgres — sin
            # esta adopción, Pelosi acabaría dos veces (hallazgo test).
            filer = (
                WatchedFiler.objects.filter(
                    kind=WatchedFiler.KIND_POLITICIAN,
                    external_id=politician["external_id"],
                ).first()
                or WatchedFiler.objects.filter(
                    kind=WatchedFiler.KIND_POLITICIAN,
                    name__iexact=politician["name"],
                ).first()
            )
            if filer is None:
                WatchedFiler.objects.create(
                    kind=WatchedFiler.KIND_POLITICIAN,
                    external_id=politician["external_id"],
                    name=politician["name"],
                    active=True,
                    cik=None,
                )
                created += 1
            else:
                filer.external_id = politician["external_id"]
                filer.active = True
                filer.save(update_fields=["external_id", "active"])
                existing += 1

        total = WatchedFiler.objects.filter(kind=WatchedFiler.KIND_POLITICIAN, active=True).count()
        self.stdout.write(
            self.style.SUCCESS(
                f"resumen: {created} nuevos · {existing} ya presentes · "
                f"roster político total: {total}"
            )
        )
