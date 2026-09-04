from __future__ import annotations

from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html
from unfold.contrib.filters.admin import FieldTextFilter, RangeDateFilter
from unfold.decorators import display

from apps.core.admin import ReadOnlyModelAdmin
from apps.filings.models import (
    Company,
    Filing,
    FilingDocument,
    IngestionBlock,
    InsiderTransaction,
)


@admin.register(Company)
class CompanyAdmin(ReadOnlyModelAdmin):
    list_display = ("panorama_link", "ticker", "cik", "name", "exchange", "sic")

    @display(description="Panorama")
    def panorama_link(self, obj: Company) -> str:
        url = reverse("panorama_company", args=[obj.ticker])
        return format_html('<a href="{}">Abrir</a>', url)

    search_fields = ("ticker", "cik", "name")
    ordering = ("ticker",)


@admin.register(Filing)
class FilingAdmin(ReadOnlyModelAdmin):
    list_display = (
        "company_ticker",
        "form_type",
        "filing_date",
        "period_of_report",
        "sec_link",
    )
    list_filter = (("form_type", FieldTextFilter), ("filing_date", RangeDateFilter))
    search_fields = ("company__ticker", "accession_number")
    ordering = ("-filing_date",)
    list_display_links = ("company_ticker",)
    compressed_fields = True

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: Filing) -> str:
        return obj.company.ticker

    @display(description="SEC")
    def sec_link(self, obj: Filing) -> str:
        if not obj.source_url:
            return "—"
        return format_html(
            '<a href="{}" target="_blank" rel="noopener">abrir ↗</a>', obj.source_url
        )


@admin.register(FilingDocument)
class FilingDocumentAdmin(ReadOnlyModelAdmin):
    list_display = (
        "filing_ticker",
        "document_type",
        "sec_link",
        "char_count",
        "created_at",
    )
    search_fields = ("filing__company__ticker",)
    list_display_links = ("filing_ticker",)
    compressed_fields = True

    @display(description="Ticker", ordering="filing__company__ticker")
    def filing_ticker(self, obj: FilingDocument) -> str:
        return obj.filing.company.ticker

    @display(description="SEC")
    def sec_link(self, obj: FilingDocument) -> str:
        url = obj.filing.source_url
        if not url:
            return "—"
        return format_html('<a href="{}" target="_blank" rel="noopener">abrir ↗</a>', url)

    @display(description="Chars")
    def char_count(self, obj: FilingDocument) -> int:
        return len(obj.full_text)


@admin.register(InsiderTransaction)
class InsiderTransactionAdmin(ReadOnlyModelAdmin):
    list_display = (
        "company_ticker",
        "transaction_date",
        "reporter_name",
        "reporter_role",
        "shares",
        "price_per_share",
        "total_value",
    )
    search_fields = ("company__ticker", "reporter_name")
    date_hierarchy = "transaction_date"

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: InsiderTransaction) -> str:
        return obj.company.ticker


@admin.register(IngestionBlock)
class IngestionBlockAdmin(ReadOnlyModelAdmin):
    list_display = ("ticker", "reason", "created_at")
    list_filter = (("reason", FieldTextFilter),)
    search_fields = ("ticker",)
