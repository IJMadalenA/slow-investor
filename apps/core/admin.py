from __future__ import annotations

from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import Group, User
from unfold.admin import ModelAdmin
from unfold.contrib.filters.admin import (
    ChoicesDropdownFilter,
    RangeDateFilter,
    RangeDateTimeFilter,
)
from unfold.decorators import display
from unfold.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm

from apps.core.models import IngestionRun, MarginAlert, SystemEvent

admin.site.unregister(User)
admin.site.unregister(Group)


class ReadOnlyModelAdmin(ModelAdmin):
    """Admin de solo lectura para datos ingestados por pipelines.

    El sistema es API-first: las escrituras vienen de la ingesta (SEC, precios,
    Tribunal), nunca del admin. Ver sí; crear/editar jamás. Borrar se
    conserva para higiene de datos.
    """

    def has_add_permission(self, request) -> bool:
        return False

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]


@admin.register(User)
class UserAdmin(BaseUserAdmin, ModelAdmin):
    form = UserChangeForm
    add_form = UserCreationForm
    change_password_form = AdminPasswordChangeForm


@admin.register(Group)
class GroupAdmin(BaseGroupAdmin, ModelAdmin):  # ty: ignore[invalid-method-override]
    pass


@admin.register(MarginAlert)
class MarginAlertAdmin(ReadOnlyModelAdmin):
    list_display = ("company_ticker", "kind", "upside_pct", "week_start", "created_at")
    list_filter = (("kind", ChoicesDropdownFilter), ("week_start", RangeDateFilter))
    search_fields = ("company__ticker",)
    ordering = ("-week_start",)

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: MarginAlert) -> str:
        return obj.company.ticker


@admin.register(IngestionRun)
class IngestionRunAdmin(ReadOnlyModelAdmin):
    list_display = ("ticker", "ok_steps", "total_steps", "corrupt_rejections", "created_at")
    list_filter = (("created_at", RangeDateTimeFilter),)
    search_fields = ("ticker",)
    ordering = ("-created_at",)


@admin.register(SystemEvent)
class SystemEventAdmin(ReadOnlyModelAdmin):
    list_display = ("kind", "company_ticker", "message", "created_at")
    list_filter = (("kind", ChoicesDropdownFilter), ("created_at", RangeDateTimeFilter))
    search_fields = ("company__ticker", "message")
    ordering = ("-created_at",)

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: SystemEvent) -> str:
        return obj.company.ticker if obj.company else "—"
