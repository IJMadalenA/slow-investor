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

    def get_readonly_fields(self, request, obj=None):
        """Todo readonly salvo order_status: la única decisión del operador.

        ReadOnlyModelAdmin fuerza TODOS los campos readonly vía este método
        (ignora el atributo readonly_fields), así que se sobreescribe aquí.
        """
        return [field.name for field in self.model._meta.fields if field.name != "order_status"]

    @staticmethod
    def ticker(obj: TradeBlueprint) -> str:
        return obj.outcome.verdict.company.ticker

    @staticmethod
    def verdict_level(obj: TradeBlueprint) -> str:
        return obj.outcome.verdict.verdict
