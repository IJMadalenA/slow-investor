"""Rellena DailyPrice.adj_close con retorno total (dividendos incluidos)."""

from __future__ import annotations

from django.core.management.base import BaseCommand
from django.db.models import F, Q

from apps.filings.models import Company
from apps.market.models import DailyPrice, DividendPayment
from apps.market.services.adjust import adjusted_closes


class Command(BaseCommand):
    help = "Calcula adj_close desde close y DividendPayment (retorno total)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=0, help="máximo de empresas")
        parser.add_argument("--ticker", default="", help="solo una empresa")

    def handle(self, *args, **options):
        companies = Company.objects.all().order_by("ticker")
        if options["ticker"]:
            companies = companies.filter(ticker=options["ticker"].upper())
        if options["limit"]:
            companies = companies[: options["limit"]]

        updated = 0
        dividend_companies = 0
        for company in companies.iterator():
            dividends = list(
                DividendPayment.objects.filter(company=company).values_list("ex_date", "amount")
            )
            if not dividends:
                # Sin dividendos el retorno total es el precio (ya split-adjusted).
                # Se refresca también si close cambió (split/restatement).
                updated += (
                    DailyPrice.objects.filter(company=company, close__gt=0)
                    .filter(Q(adj_close__isnull=True) | ~Q(adj_close=F("close")))
                    .update(adj_close=F("close"))
                )
                continue
            dividend_companies += 1
            prices = list(
                DailyPrice.objects.filter(company=company, close__gt=0)
                .order_by("trade_date")
                .values_list("trade_date", "close")
            )
            adjusted = dict(adjusted_closes(prices, dividends))
            rows = list(
                DailyPrice.objects.filter(company=company).only("id", "trade_date", "adj_close")
            )
            changed = []
            for row in rows:
                value = adjusted.get(row.trade_date)
                if value is not None and row.adj_close != value:
                    row.adj_close = value
                    changed.append(row)
            if changed:
                DailyPrice.objects.bulk_update(changed, ["adj_close"], batch_size=1000)
                updated += len(changed)

        total = DailyPrice.objects.count()
        covered = DailyPrice.objects.filter(adj_close__isnull=False).count()
        self.stdout.write(
            f"empresas con dividendo: {dividend_companies}; filas actualizadas: {updated}; "
            f"cobertura adj_close: {covered}/{total} "
            f"({covered / total * 100:.1f}%)"
            if total
            else "sin precios"
        )
