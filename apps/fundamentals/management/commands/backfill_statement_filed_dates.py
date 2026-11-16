"""Rellena Statement.filed_date desde el primer 10-K/10-Q posterior al cierre."""

from django.core.management.base import BaseCommand
from django.db.models import OuterRef, Subquery

from apps.filings.models import Filing
from apps.fundamentals.models import Statement


class Command(BaseCommand):
    help = "Backfill point-in-time de Statement.filed_date desde Filing."

    def handle(self, *args, **options):
        first_filing = (
            Filing.objects.filter(
                company_id=OuterRef("company_id"),
                period_of_report=OuterRef("period_end"),
                form_type__in=("10-K", "10-Q"),
                filing_date__gte=OuterRef("period_end"),
            )
            .order_by("filing_date")
            .values("filing_date")[:1]
        )
        updated = Statement.objects.filter(filed_date__isnull=True).update(
            filed_date=Subquery(first_filing)
        )
        self.stdout.write(f"filed_date rellenados: {updated}")
