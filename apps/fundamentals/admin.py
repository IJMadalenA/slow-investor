from __future__ import annotations

from django.contrib import admin
from unfold.contrib.filters.admin import FieldTextFilter, RangeDateFilter
from unfold.decorators import display

from apps.core.admin import ReadOnlyModelAdmin
from apps.fundamentals.models import Statement, ValuationFact
from apps.fundamentals.services.ratios import current_ratio, debt_to_equity


@admin.register(Statement)
class StatementAdmin(ReadOnlyModelAdmin):
    list_display = (
        "company_ticker",
        "statement_type",
        "period_end",
        "fiscal_year",
        "currency",
        "current_ratio_col",
        "debt_equity_col",
    )
    list_filter = (("statement_type", FieldTextFilter), ("period_end", RangeDateFilter))
    search_fields = ("company__ticker",)
    ordering = ("-period_end",)
    compressed_fields = True

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: Statement) -> str:
        return obj.company.ticker

    @display(description="Current ratio")
    def current_ratio_col(self, obj: Statement) -> str:
        if obj.statement_type != "balance":
            return "—"
        value = current_ratio(obj.data)
        return "—" if value is None else f"{value:.2f}"

    @display(description="Debt / Equity")
    def debt_equity_col(self, obj: Statement) -> str:
        if obj.statement_type != "balance":
            return "—"
        value = debt_to_equity(obj.data)
        return "—" if value is None else f"{value:.2f}"


@admin.register(ValuationFact)
class ValuationFactAdmin(ReadOnlyModelAdmin):
    list_display = ("company_ticker", "period_end", "fair_value", "model_used", "source")
    search_fields = ("company__ticker",)
    ordering = ("-period_end",)

    @staticmethod
    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(obj: ValuationFact) -> str:
        return obj.company.ticker
