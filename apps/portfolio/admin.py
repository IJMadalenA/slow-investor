from __future__ import annotations

from datetime import date

from django.contrib import admin, messages
from django.db.models import OuterRef, QuerySet, Subquery
from django.http import HttpRequest, HttpResponse
from django.urls import reverse
from django.utils.html import format_html
from unfold.admin import ModelAdmin
from unfold.contrib.filters.admin import (
    ChoicesDropdownFilter,
    RangeDateFilter,
    RelatedDropdownFilter,
)
from unfold.decorators import action, display
from unfold.enums import ActionVariant

from apps.market.models import DailyPrice
from apps.portfolio.models import Position


@admin.register(Position)
class PositionAdmin(ModelAdmin):
    """Único modelo escribible del admin (Fase 73): el registro de trades vive
    aquí, no en Teable. El resto del admin sigue readonly por doctrina."""

    # --- Changelist ---
    list_display = [
        "company_header",
        "shares",
        "average_buy_price",
        "entry_date",
        "last_close",
        "position_value",
        "pnl_pct",
        "status_label",
    ]
    list_display_links = ["company_header"]
    list_filter = [
        ("status", ChoicesDropdownFilter),
        ("company", RelatedDropdownFilter),
        ("entry_date", RangeDateFilter),
    ]
    list_filter_submit = True
    list_fullwidth = True
    date_hierarchy = "entry_date"
    search_fields = ["company__ticker", "company__name"]
    ordering = ["-entry_date"]
    actions = ["close_selected", "reopen_selected"]

    # --- Change form ---
    autocomplete_fields = ["company"]
    readonly_fields = ["last_close", "position_value", "pnl_pct", "days_held"]
    fieldsets = (
        (
            "Posición",
            {"fields": ("company", "shares", "average_buy_price", "entry_date", "status")},
        ),
        (
            "Mercado (solo lectura)",
            {"fields": ("last_close", "position_value", "pnl_pct", "days_held")},
        ),
    )
    compressed_fields = True
    warn_unsaved_form = True

    # --- Acciones rápidas (fila, detalle y bulk) ---
    actions_row = ["close_position", "reopen_position"]
    actions_detail = ["close_position", "reopen_position"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Position]:
        latest = (
            DailyPrice.objects.filter(company=OuterRef("company"))
            .order_by("-trade_date")
            .values("close")[:1]
        )
        return (
            super()
            .get_queryset(request)
            .select_related("company")
            .annotate(last_close_price=Subquery(latest))
        )

    def get_changeform_initial_data(self, request: HttpRequest) -> dict:
        """Creación rápida: fecha de entrada pre-rellenada con hoy."""
        return {"entry_date": date.today()}

    def _latest_close(self, obj: Position) -> float | None:
        close = getattr(obj, "last_close_price", None)
        if close is None:
            row = DailyPrice.objects.filter(company=obj.company).order_by("-trade_date").first()
            close = row.close if row else None
        return float(close) if close is not None else None

    def _set_status(self, request: HttpRequest, object_id: str, status: str) -> HttpResponse:
        position = Position.objects.filter(pk=object_id).select_related("company").first()
        if position is None:
            messages.error(request, "Posición no encontrada")
        elif position.status == status:
            messages.warning(request, f"{position.company.ticker} ya estaba {status}")
        else:
            position.status = status
            position.save(update_fields=["status", "updated_at"])
            messages.success(request, f"{position.company.ticker}: {position.status} → {status}")
        return HttpResponse(headers={"HX-Redirect": reverse("admin:portfolio_position_changelist")})

    @action(  # ty: ignore[call-non-callable]
        description="Cerrar",
        icon="lock",
        variant=ActionVariant.DANGER,
        dialog={
            "title": "Cerrar posición",
            "description": "Marcar la posición como CLOSED.",
            "form_class": None,
            "form_submit_text": "Cerrar",
        },
    )
    def close_position(self, request: HttpRequest, form, object_id: str) -> HttpResponse:
        return self._set_status(request, object_id, Position.Status.CLOSED)

    @action(  # ty: ignore[call-non-callable]
        description="Reabrir",
        icon="lock_open",
        dialog={
            "title": "Reabrir posición",
            "description": "Marcar la posición como ACTIVE.",
            "form_class": None,
            "form_submit_text": "Reabrir",
        },
    )
    def reopen_position(self, request: HttpRequest, form, object_id: str) -> HttpResponse:
        return self._set_status(request, object_id, Position.Status.ACTIVE)

    @admin.action(description="Cerrar seleccionadas")
    def close_selected(self, request: HttpRequest, queryset: QuerySet[Position]) -> None:
        updated = queryset.filter(status=Position.Status.ACTIVE).update(
            status=Position.Status.CLOSED
        )
        messages.success(request, f"{updated} posiciones cerradas")

    @admin.action(description="Reabrir seleccionadas")
    def reopen_selected(self, request: HttpRequest, queryset: QuerySet[Position]) -> None:
        updated = queryset.filter(status=Position.Status.CLOSED).update(
            status=Position.Status.ACTIVE
        )
        messages.success(request, f"{updated} posiciones reabiertas")

    # --- Columnas ---

    @display(description="Empresa", ordering="company__ticker", header=True)
    def company_header(self, obj: Position) -> tuple[str, str]:
        return obj.company.ticker, obj.company.name or "—"

    @display(description="Último precio")
    def last_close(self, obj: Position) -> str:
        close = self._latest_close(obj)
        return f"{close:.2f}" if close is not None else "—"

    @display(description="Valor")
    def position_value(self, obj: Position) -> str:
        close = self._latest_close(obj)
        if close is None:
            close = float(obj.average_buy_price)
        return f"{float(obj.shares) * close:,.2f}"

    @display(description="P&L %")
    def pnl_pct(self, obj: Position) -> str:
        close = self._latest_close(obj)
        cost = float(obj.average_buy_price) if obj.average_buy_price else 0.0
        if close is None or not cost:
            return "—"
        pnl = (close - cost) / cost * 100
        color = "green" if pnl >= 0 else "red"
        return format_html(
            '<span class="text-{}-600 dark:text-{}-400">{}%</span>',
            color,
            color,
            f"{pnl:+.2f}",
        )

    @display(description="Días en cartera")
    def days_held(self, obj: Position) -> int | None:
        return (date.today() - obj.entry_date).days if obj.entry_date else None

    @display(description="Status", label={"ACTIVE": "success", "CLOSED": "danger"})
    def status_label(self, obj: Position) -> str:
        return obj.status
