from __future__ import annotations

from django.contrib import admin

from apps.core.admin import ReadOnlyModelAdmin
from apps.tactics.models import TradeBlueprint


@admin.register(TradeBlueprint)
class TradeBlueprintAdmin(ReadOnlyModelAdmin):
    """Auditoría de pólizas tácticas. El único campo vivo es order_status:
    el operador registra la ejecución real; la matemática queda congelada."""

    list_display = (
        "ticker",
        "verdict_level",
        "status",
        "order_status",
        "shares",
        "entry_price",
        "sl_price",
        "tp_price",
        "capital_at_risk",
        "created_at",
    )
    list_filter = ("status", "order_status", "entry_tif", "oco_tif")
    search_fields = ("outcome__verdict__company__ticker",)
    ordering = ("-created_at",)
    readonly_fields = [f.name for f in TradeBlueprint._meta.fields if f.name != "order_status"]

    @staticmethod
    def ticker(obj: TradeBlueprint) -> str:
        return obj.outcome.verdict.company.ticker

    @staticmethod
    def verdict_level(obj: TradeBlueprint) -> str:
        return obj.outcome.verdict.verdict
