from __future__ import annotations

from django.contrib import admin
from unfold.decorators import display

from apps.market.models import DailyPrice
from apps.portfolio.models import Position


@admin.register(Position)
class PositionAdmin(admin.ModelAdmin):
    """Único modelo escribible del admin (Fase 73): el registro de trades vive
    aquí, no en Teable. El resto del admin sigue readonly por doctrina."""

    list_display = [
        "company_ticker",
        "average_buy_price",
        "shares",
        "entry_date",
        "last_close",
        "pnl_pct",
        "status_label",
    ]
    list_filter = ["status"]
    search_fields = ["company__ticker"]
    ordering = ["-entry_date"]

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: Position) -> str:
        return obj.company.ticker

    @display(description="Último precio")
    def last_close(self, obj: Position) -> float | None:
        latest = DailyPrice.objects.filter(company=obj.company).order_by("-trade_date").first()
        return latest.close if latest else None

    @display(description="P&L %")
    def pnl_pct(self, obj: Position) -> str:
        latest = DailyPrice.objects.filter(company=obj.company).order_by("-trade_date").first()
        if not latest or not obj.average_buy_price:
            return "—"
        pnl = (latest.close - float(obj.average_buy_price)) / float(obj.average_buy_price) * 100
        return f"{pnl:+.2f}%"

    @display(description="Status", label={"ACTIVE": "success", "CLOSED": "danger"})
    def status_label(self, obj: Position) -> str:
        return obj.status
