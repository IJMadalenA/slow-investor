"""Backfill de sector/SIC para el universo líquido (FMP -> EDGAR)."""

from __future__ import annotations

from django.core.management.base import BaseCommand
from django.db.models import Avg, Count, F

from apps.filings.models import Company
from apps.filings.services.profile import enrich_company, fetch_sic_from_edgar
from apps.market.models import DailyPrice


class Command(BaseCommand):
    help = "Rellena Company.sector/sic para las empresas más líquidas."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=500)

    def handle(self, *args, **options):
        raw = list(
            DailyPrice.objects.values("company_id")
            .annotate(adv=Avg(F("close") * F("volume")), n=Count("id"))
            .filter(n__gte=15, adv__gt=0)
            .order_by("-adv")[: options["limit"]]
        )
        companies = list(Company.objects.filter(id__in=[r["company_id"] for r in raw], sector=""))
        changed = 0
        for company in companies:
            before = (company.sector, company.sic)
            enrich_company(company)
            if not company.sector and company.cik:
                sic = fetch_sic_from_edgar(company.cik)
                if sic and not company.sic:
                    company.sic = sic
                    company.save(update_fields=["sic"])
            if (company.sector, company.sic) != before:
                changed += 1
        total = Company.objects.filter(daily_prices__isnull=False).distinct().count()
        known = (
            Company.objects.filter(daily_prices__isnull=False).exclude(sector="").distinct().count()
        )
        self.stdout.write(
            f"empresas revisadas: {len(companies)}; cambiadas: {changed}; "
            f"sector conocido: {known}/{total} ({known / total * 100:.1f}%)"
            if total
            else "sin precios"
        )
