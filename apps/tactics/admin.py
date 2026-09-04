from __future__ import annotations

from django import forms
from django.contrib import admin
from django.http import HttpRequest
from unfold.contrib.filters.admin import ChoicesDropdownFilter

from apps.core.admin import ReadOnlyModelAdmin
from apps.core.models import SystemEvent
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
    list_filter = (
        ("status", ChoicesDropdownFilter),
        ("order_status", ChoicesDropdownFilter),
        ("entry_tif", ChoicesDropdownFilter),
        ("oco_tif", ChoicesDropdownFilter),
    )
    search_fields = ("outcome__verdict__company__ticker",)
    ordering = ("-created_at",)

    def get_readonly_fields(self, request, obj=None):
        """Todo readonly salvo order_status: la única decisión del operador.

        ReadOnlyModelAdmin fuerza TODOS los campos readonly vía este método
        (ignora el atributo readonly_fields), así que se sobreescribe aquí.
        """
        return [field.name for field in self.model._meta.fields if field.name != "order_status"]

    def save_model(  # ty: ignore[invalid-method-override]
        self,
        request: HttpRequest,
        obj: TradeBlueprint,
        form: forms.Form,
        change: bool,
    ) -> None:
        """Fase D (D-1): la única decisión humana del sistema queda en el ledger.

        El cambio de order_status se audita SIEMPRE (sin dedup: cada mutación
        es una acción humana distinta), antes de validar contra la máquina de
        estados que clean() aplica en el form del admin.
        """
        previous: str | None = None
        if change and obj.pk:
            previous = (
                TradeBlueprint.objects.filter(pk=obj.pk)
                .values_list("order_status", flat=True)
                .first()
            )
        super().save_model(request, obj, form, change)
        if not change or previous == obj.order_status:
            return
        company = obj.outcome.verdict.company
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.TACTICS,
            company=company,
            message=(
                f"{company.ticker}: order_status {previous or 'vacío'} → "
                f"{obj.order_status or 'vacío'} (operador)"
            ),
            payload={
                "ticker": company.ticker,
                "from": previous,
                "to": obj.order_status,
                "blueprint": str(obj.pk),
            },
        )

    @staticmethod
    def ticker(obj: TradeBlueprint) -> str:
        return obj.outcome.verdict.company.ticker

    @staticmethod
    def verdict_level(obj: TradeBlueprint) -> str:
        return obj.outcome.verdict.verdict
