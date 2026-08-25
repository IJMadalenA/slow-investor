from __future__ import annotations

from django.contrib import admin
from unfold.decorators import display

from apps.core.admin import ReadOnlyModelAdmin
from apps.market.models import DailyPrice, SweepSurvivor


@admin.register(DailyPrice)
class DailyPriceAdmin(ReadOnlyModelAdmin):
    list_display = ["company_ticker", "trade_date", "close", "open", "high", "low", "volume"]
    list_filter = ["trade_date"]
    search_fields = ["company__ticker"]
    ordering = ["-trade_date"]
    date_hierarchy = "trade_date"

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: DailyPrice) -> str:
        return obj.company.ticker


@admin.register(SweepSurvivor)
class SweepSurvivorAdmin(ReadOnlyModelAdmin):
    list_display = (
        "company_ticker",
        "swept_at",
        "fcf_yield_pct",
        "debt_to_equity",
        "revenue_growth",
        "gross_margin",
    )
    list_filter = ("swept_at",)
    search_fields = ("company__ticker",)
    date_hierarchy = "swept_at"

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: SweepSurvivor) -> str:
        return obj.company.ticker

    @display(description="FCF yield")
    def fcf_yield_pct(self, obj: SweepSurvivor) -> str:
        return "—" if obj.fcf_yield is None else f"{obj.fcf_yield * 100:.1f}%"
