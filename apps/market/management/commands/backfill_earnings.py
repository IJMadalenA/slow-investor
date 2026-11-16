"""Backfill del calendario de earnings para el universo líquido."""

from __future__ import annotations

import time

from django.core.management.base import BaseCommand
from django.db.models import Avg, Count, F

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.market.services.earnings import ingest_earnings


class Command(BaseCommand):
    help = "Descarga fechas de earnings (yfinance) para empresas líquidas."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=500)
        parser.add_argument("--tickers", default="", help="lista separada por comas")

    def handle(self, *args, **options):
        if options["tickers"]:
            companies = list(
                Company.objects.filter(
                    ticker__in=[
                        t.strip().upper() for t in options["tickers"].split(",") if t.strip()
                    ]
                )
            )
        else:
            raw = list(
                DailyPrice.objects.values("company_id")
                .annotate(adv=Avg(F("close") * F("volume")), n=Count("id"))
                .filter(n__gte=15, adv__gt=0)
                .order_by("-adv")[: options["limit"]]
            )
            companies = list(Company.objects.in_bulk([r["company_id"] for r in raw]).values())

        total = 0
        failed = 0
        for company in companies:
            try:
                total += ingest_earnings(company.ticker)
            except Exception as exc:  # yfinance falla por ticker, no debe cortar el lote
                failed += 1
                self.stderr.write(f"{company.ticker}: {exc}")
            time.sleep(0.2)
        self.stdout.write(
            f"empresas: {len(companies)}; eventos: {total}; fallos: {failed}; "
            f"cobertura eventos: "
            f"{Company.objects.filter(earnings__isnull=False).distinct().count()}"
        )
