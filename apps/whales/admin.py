"""Admin de ballenas (F56.e.8): alta densidad, badges semánticos, cero N+1.

Todos los listados heredan ReadOnlyModelAdmin (solo lectura, delete para
higiene). Los enlaces cruzados usan Subquery anotada para resolver la Company
por ticker SIN queries por fila.
"""

from __future__ import annotations

from django.contrib import admin
from django.db.models import Count, OuterRef, Subquery
from django.urls import reverse
from django.utils.html import format_html
from unfold.contrib.filters.admin import (
    BooleanRadioFilter,
    ChoicesDropdownFilter,
    FieldTextFilter,
    RangeDateFilter,
    RelatedDropdownFilter,
)
from unfold.decorators import display

from apps.core.admin import ReadOnlyModelAdmin
from apps.whales.models import Filer13FHolding, FilerTransaction, WatchedFiler

_PARTY_BADGE = {
    "D": ("D", "#1d4ed8"),  # azul institucional
    "R": ("R", "#7f1d1d"),  # rojo oscuro
    "I": ("I", "#6b7280"),  # gris neutro
}

_SIDE_BADGE = {
    "BUY": ("BUY", "rgba(5,150,105,0.18)", "#059669"),  # esmeralda translúcido
    "SELL": ("SELL", "rgba(220,38,38,0.18)", "#dc2626"),  # carmesí translúcido
}


def _badge(label: str, background: str, color: str, mono: bool = False) -> str:
    font = "font-family:var(--font-mono,monospace);" if mono else ""
    return format_html(
        '<span style="background:{};color:{};padding:1px 7px;border-radius:4px;'
        'font-size:0.72rem;font-weight:600;{}">{}</span>',
        background,
        color,
        font,
        label,
    )


def _company_pk_subquery(ticker_field: str = "ticker"):
    from apps.filings.models import Company

    return Subquery(Company.objects.filter(ticker=OuterRef(ticker_field)).values("pk")[:1])


def _company_change_url(company_pk: int) -> str:
    return reverse("admin:filings_company_change", args=[company_pk])


def _lag_cell(lag_days: int) -> str:
    """Badge de retraso de publicación: verde ≤15d · ámbar 16-30 · rojo >30."""
    if lag_days <= 15:
        color, label = "#059669", f"{lag_days}d"
    elif lag_days <= 30:
        color, label = "#d97706", f"{lag_days}d"
    else:
        color, label = "#dc2626", f"{lag_days}d ⚠"
    return format_html(
        '<span style="color:{};font-family:var(--font-mono,monospace);'
        'font-size:0.72rem;font-weight:600;">{}</span>',
        color,
        label,
    )


class WatchedFilerAdmin(ReadOnlyModelAdmin):
    list_display = (
        "name_link",
        "kind_badge",
        "party_badge",
        "chamber_state",
        "active_toggle",
        "total_signals_link",
        "notes_preview",
    )
    list_filter = (
        ("kind", ChoicesDropdownFilter),
        ("active", BooleanRadioFilter),
        ("party", FieldTextFilter),
        ("chamber", FieldTextFilter),
        ("state", FieldTextFilter),
    )
    search_fields = ("name", "notes", "cik", "external_id")
    readonly_fields = ("external_id", "created_at")
    list_per_page = 50

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .annotate(
                tx_count=Count("transactions", distinct=True),
                holding_count=Count("holdings_13f", distinct=True),
            )
        )

    @display(description="Filer", ordering="name")
    def name_link(self, obj: WatchedFiler) -> str:
        url = reverse("admin:whales_watchedfiler_change", args=[obj.pk])
        return format_html('<a href="{}">{}</a>', url, obj.name)

    @display(description="Tipo")
    def kind_badge(self, obj: WatchedFiler) -> str:
        if obj.kind == WatchedFiler.KIND_SUPERINVESTOR:
            return _badge("13F", "rgba(126,34,206,0.18)", "#a855f7")
        return _badge("POL", "rgba(30,58,138,0.18)", "#60a5fa")

    @display(description="Partido", ordering="party")
    def party_badge(self, obj: WatchedFiler) -> str:
        if not obj.party:
            return "—"
        label, color = _PARTY_BADGE.get(obj.party, (obj.party, "#6b7280"))
        return _badge(label, "transparent", color)

    @display(description="Cámara / Estado")
    def chamber_state(self, obj: WatchedFiler) -> str:
        if not obj.chamber:
            return "—"
        state = f" ({obj.state})" if obj.state else ""
        return format_html(
            '<span style="font-family:var(--font-mono,monospace);font-size:0.72rem;">{}{}</span>',
            obj.chamber,
            state,
        )

    @display(description="Activo", boolean=True)
    def active_toggle(self, obj: WatchedFiler) -> bool:
        return obj.active

    @display(description="Señales")
    def total_signals_link(self, obj: WatchedFiler) -> str:
        tx_count = getattr(obj, "tx_count", 0)
        holding_count = getattr(obj, "holding_count", 0)
        total = tx_count + holding_count
        if tx_count:
            url = reverse("admin:whales_filertransaction_changelist")
            href = f"{url}?filer__id__exact={obj.pk}"
        elif holding_count:
            url = reverse("admin:whales_filer13fholding_changelist")
            href = f"{url}?filer__id__exact={obj.pk}"
        else:
            return '<span style="color:#6b7280;">0</span>'
        return format_html('<a href="{}"><b>{}</b></a>', href, total)

    @display(description="Comités / Enfoque")
    def notes_preview(self, obj: WatchedFiler) -> str:
        if not obj.notes:
            return "—"
        preview = obj.notes[:40] + ("…" if len(obj.notes) > 40 else "")
        return format_html('<span title="{}">{}</span>', obj.notes, preview)


class FilerTransactionAdmin(ReadOnlyModelAdmin):
    list_display = (
        "tx_date_formatted",
        "filer_link",
        "ticker_badge",
        "side_badge",
        "amount_range_display",
        "disclosure_lag",
        "filing_date_formatted",
    )
    list_filter = (
        ("side", ChoicesDropdownFilter),
        ("filer", RelatedDropdownFilter),
        ("filer__party", FieldTextFilter),
        ("filer__chamber", FieldTextFilter),
        ("tx_date", RangeDateFilter),
        ("filing_date", RangeDateFilter),
        ("amount_range", FieldTextFilter),
    )
    search_fields = ("ticker", "company_name", "filer__name", "transaction_id")
    date_hierarchy = "tx_date"

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .select_related("filer")
            .annotate(company_pk=_company_pk_subquery())
        )

    @display(description="Transacción", ordering="tx_date")
    def tx_date_formatted(self, obj: FilerTransaction) -> str:
        return format_html(
            '<span style="font-family:var(--font-mono,monospace);">{}</span>',
            obj.tx_date.isoformat(),
        )

    @display(description="Filer")
    def filer_link(self, obj: FilerTransaction) -> str:
        url = reverse("admin:whales_watchedfiler_change", args=[obj.filer_id])  # ty: ignore[unresolved-attribute]
        party = _PARTY_BADGE.get(obj.filer.party)
        party_html = _badge(party[0], "transparent", party[1]) if party and obj.filer.party else ""
        return format_html('{} <a href="{}">{}</a>', party_html, url, obj.filer.name)

    @display(description="Ticker")
    def ticker_badge(self, obj: FilerTransaction) -> str:
        mono = "font-family:var(--font-mono,monospace);font-weight:600;"
        if obj.company_pk:  # ty: ignore[unresolved-attribute]
            url = _company_change_url(obj.company_pk)  # ty: ignore[unresolved-attribute]
            return format_html('<a href="{}" style="{}">{}</a>', url, mono, obj.ticker)
        return format_html('<span style="{}">{}</span>', mono, obj.ticker)

    @display(description="Side", ordering="side")
    def side_badge(self, obj: FilerTransaction) -> str:
        label, background, color = _SIDE_BADGE[obj.side]
        return _badge(label, background, color)

    @display(description="Tramo")
    def amount_range_display(self, obj: FilerTransaction) -> str:
        return format_html(
            '<span style="font-family:var(--font-mono,monospace);">{}</span>',
            obj.amount_range,
        )

    @display(description="Lag")
    def disclosure_lag(self, obj: FilerTransaction) -> str:
        lag = (obj.filing_date - obj.tx_date).days
        return _lag_cell(lag)

    @display(description="Publicación", ordering="filing_date")
    def filing_date_formatted(self, obj: FilerTransaction) -> str:
        return format_html(
            '<span style="font-family:var(--font-mono,monospace);">{}</span>',
            obj.filing_date.isoformat(),
        )


class Filer13FHoldingAdmin(ReadOnlyModelAdmin):
    list_display = (
        "quarter_badge",
        "filer_link",
        "ticker_or_cusip",
        "issuer_name_truncated",
        "value_usd_formatted",
        "shares_formatted",
    )
    list_filter = (
        ("quarter", FieldTextFilter),
        ("filer", RelatedDropdownFilter),
        ("issuer_ticker", FieldTextFilter),
    )
    search_fields = ("issuer_name", "cusip", "issuer_ticker", "filer__name")

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .select_related("filer")
            .annotate(company_pk=_company_pk_subquery("issuer_ticker"))
        )

    @display(description="Trimestre", ordering="quarter")
    def quarter_badge(self, obj: Filer13FHolding) -> str:
        return format_html(
            '<span style="font-family:var(--font-mono,monospace);font-weight:600;">{}</span>',
            obj.quarter,
        )

    @display(description="Filer")
    def filer_link(self, obj: Filer13FHolding) -> str:
        url = reverse("admin:whales_watchedfiler_change", args=[obj.filer_id])  # ty: ignore[unresolved-attribute]
        return format_html('<a href="{}">{}</a>', url, obj.filer.name)

    @display(description="Ticker / CUSIP")
    def ticker_or_cusip(self, obj: Filer13FHolding) -> str:
        mono = "font-family:var(--font-mono,monospace);"
        if obj.issuer_ticker and obj.company_pk:  # ty: ignore[unresolved-attribute]
            url = _company_change_url(obj.company_pk)  # ty: ignore[unresolved-attribute]
            return format_html('<a href="{}" style="{}">{}</a>', url, mono, obj.issuer_ticker)
        if obj.issuer_ticker:
            return format_html('<span style="{}">{}</span>', mono, obj.issuer_ticker)
        return format_html('<span style="{};color:#6b7280;">{}</span>', mono, obj.cusip)

    @display(description="Emisor")
    def issuer_name_truncated(self, obj: Filer13FHolding) -> str:
        name = obj.issuer_name[:34] + ("…" if len(obj.issuer_name) > 34 else "")
        return format_html('<span title="{}">{}</span>', obj.issuer_name, name)

    @display(description="Valor USD", ordering="value_usd")
    def value_usd_formatted(self, obj: Filer13FHolding) -> str:
        return format_html(
            '<div style="text-align:right;font-family:var(--font-mono,monospace);">${}</div>',
            f"{obj.value_usd:,.0f}",
        )

    @display(description="Acciones", ordering="shares")
    def shares_formatted(self, obj: Filer13FHolding) -> str:
        return format_html(
            '<div style="text-align:right;font-family:var(--font-mono,monospace);">{}</div>',
            f"{obj.shares:,}",
        )


print(">>> ID WatchedFiler:", id(WatchedFiler), "· site:", id(admin.site._registry))
