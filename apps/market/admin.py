from __future__ import annotations

from django.contrib import admin
from unfold.admin import ModelAdmin
from unfold.decorators import display

from apps.market.models import DailyPrice


@admin.register(DailyPrice)
class DailyPriceAdmin(ModelAdmin):
    list_display = ["company_ticker", "trade_date", "close", "open", "high", "low", "volume"]
    list_filter = ["trade_date"]
    search_fields = ["company__ticker"]
    ordering = ["-trade_date"]
    date_hierarchy = "trade_date"

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: DailyPrice) -> str:
        return obj.company.ticker
