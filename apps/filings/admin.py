from __future__ import annotations

from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html
from unfold.admin import ModelAdmin
from unfold.decorators import display

from apps.filings.models import (
    Company,
    Filing,
    FilingDocument,
    IngestionBlock,
    InsiderTransaction,
)


@admin.register(Company)
class CompanyAdmin(ModelAdmin):
    list_display = ("panorama_link", "ticker", "cik", "name", "exchange", "sic")

    @display(description="Panorama")
    def panorama_link(self, obj: Company) -> str:
        url = reverse("panorama_company", args=[obj.ticker])
        return format_html('<a href="{}">Abrir</a>', url)

    search_fields = ("ticker", "cik", "name")
    ordering = ("ticker",)


@admin.register(Filing)
class FilingAdmin(ModelAdmin):
    list_display = (
        "company_ticker",
        "form_type",
        "filing_date",
        "period_of_report",
        "accession_number",
    )
    list_filter = ("form_type", "filing_date")
    search_fields = ("company__ticker", "accession_number")
    ordering = ("-filing_date",)
    compressed_fields = True

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: Filing) -> str:
        return obj.company.ticker


@admin.register(FilingDocument)
class FilingDocumentAdmin(ModelAdmin):
    list_display = ("filing_ticker", "document_type", "char_count", "created_at")
    search_fields = ("filing__company__ticker",)
    readonly_fields = ("full_text",)
    compressed_fields = True

    @display(description="Ticker", ordering="filing__company__ticker")
    def filing_ticker(self, obj: FilingDocument) -> str:
        return obj.filing.company.ticker

    @display(description="Chars")
    def char_count(self, obj: FilingDocument) -> int:
        return len(obj.full_text)


@admin.register(InsiderTransaction)
class InsiderTransactionAdmin(ModelAdmin):
    list_display = (
        "company_ticker",
        "transaction_date",
        "reporter_name",
        "reporter_role",
        "shares",
        "price_per_share",
        "total_value",
    )
    list_filter = ("transaction_date",)
    search_fields = ("company__ticker", "reporter_name")
    date_hierarchy = "transaction_date"

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: InsiderTransaction) -> str:
        return obj.company.ticker


@admin.register(IngestionBlock)
class IngestionBlockAdmin(ModelAdmin):
    list_display = ("ticker", "reason", "created_at")
    list_filter = ("reason",)
    search_fields = ("ticker",)
