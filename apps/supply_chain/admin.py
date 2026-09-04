from __future__ import annotations

from django.contrib import admin
from unfold.admin import TabularInline
from unfold.contrib.filters.admin import ChoicesDropdownFilter, FieldTextFilter
from unfold.decorators import display

from apps.core.admin import ReadOnlyModelAdmin
from apps.supply_chain.models import (
    CustomerMention,
    DiscoveryQueue,
    Extraction,
    RiskMention,
    SupplierMention,
    ThesisTransition,
    TribunalVerdict,
    VerdictOutcome,
)

VERDICT_LABELS = {
    "HIDDEN BUY": "success",
    "CONTRARIAN SELL": "danger",
    "HOLD": "info",
    "FRAGILE ALERT": "warning",
}

RISK_SEVERITY_LABELS = {"low": "info", "medium": "warning", "high": "danger"}


class SupplierMentionInline(TabularInline):
    model = SupplierMention
    extra = 0
    readonly_fields = ["name", "material_or_service", "confidence", "evidence"]
    can_delete = False


class CustomerMentionInline(TabularInline):
    model = CustomerMention
    extra = 0
    readonly_fields = ["name", "concentration_pct", "confidence", "evidence"]
    can_delete = False


class RiskMentionInline(TabularInline):
    model = RiskMention
    extra = 0
    readonly_fields = ["category", "severity", "summary", "evidence"]
    can_delete = False


@admin.register(Extraction)
class ExtractionAdmin(ReadOnlyModelAdmin):
    list_display = [
        "company_ticker",
        "filing_form",
        "model",
        "status",
        "verdict_label",
        "created_at",
    ]
    list_filter = [
        ("status", FieldTextFilter),
        ("strategic_verdict", FieldTextFilter),
        ("model", FieldTextFilter),
    ]
    search_fields = ["company__ticker", "verdict_rationale"]
    ordering = ["-created_at"]
    inlines = [SupplierMentionInline, CustomerMentionInline, RiskMentionInline]
    readonly_fields = [
        "company",
        "filing",
        "model",
        "status",
        "strategic_verdict",
        "verdict_rationale",
    ]

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: Extraction) -> str:
        return obj.company.ticker

    @display(description="Filing")
    def filing_form(self, obj: Extraction) -> str:
        return f"{obj.filing.form_type} · {obj.filing.filing_date or '—'}"

    @display(description="Veredicto", ordering="strategic_verdict", label=VERDICT_LABELS)
    def verdict_label(self, obj: Extraction) -> str:
        return obj.strategic_verdict or "—"


@admin.register(SupplierMention)
class SupplierMentionAdmin(ReadOnlyModelAdmin):
    list_display = ["name", "extraction_ticker", "material_or_service", "confidence"]
    search_fields = ["name", "extraction__company__ticker"]
    ordering = ["-extraction__created_at"]
    list_filter = [("extraction__company__ticker", FieldTextFilter)]

    @display(description="Ticker", ordering="extraction__company__ticker")
    def extraction_ticker(self, obj: SupplierMention) -> str:
        return obj.extraction.company.ticker


@admin.register(CustomerMention)
class CustomerMentionAdmin(ReadOnlyModelAdmin):
    list_display = ["name", "extraction_ticker", "concentration_pct", "confidence"]
    search_fields = ["name", "extraction__company__ticker"]
    ordering = ["-extraction__created_at"]
    list_filter = [("extraction__company__ticker", FieldTextFilter)]

    @display(description="Ticker", ordering="extraction__company__ticker")
    def extraction_ticker(self, obj: CustomerMention) -> str:
        return obj.extraction.company.ticker


@admin.register(RiskMention)
class RiskMentionAdmin(ReadOnlyModelAdmin):
    list_display = ["category", "extraction_ticker", "summary", "severity_label"]
    search_fields = ["summary", "extraction__company__ticker"]
    ordering = ["-extraction__created_at"]
    list_filter = [
        ("category", FieldTextFilter),
        ("severity", FieldTextFilter),
        ("extraction__company__ticker", FieldTextFilter),
    ]

    @display(description="Ticker", ordering="extraction__company__ticker")
    def extraction_ticker(self, obj: RiskMention) -> str:
        return obj.extraction.company.ticker

    @display(description="Severidad", label=RISK_SEVERITY_LABELS)
    def severity_label(self, obj: RiskMention) -> str:
        return obj.severity or "—"


@admin.register(TribunalVerdict)
class TribunalVerdictAdmin(ReadOnlyModelAdmin):
    list_display = (
        "company_ticker",
        "verdict",
        "source",
        "model",
        "estimated_cost",
        "created_at",
    )
    # ponytail: sin filtro de created_at — date_hierarchy ya lo cubre.
    list_filter = (
        ("verdict", ChoicesDropdownFilter),
        "source",
    )
    search_fields = ("company__ticker", "rationale")
    ordering = ("-created_at",)
    date_hierarchy = "created_at"

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: TribunalVerdict) -> str:
        return obj.company.ticker


@admin.register(VerdictOutcome)
class VerdictOutcomeAdmin(ReadOnlyModelAdmin):
    list_display = (
        "company_ticker",
        "verdict_level",
        "status",
        "alpha_pct",
        "base_date",
        "final_date",
    )
    list_filter = (("status", ChoicesDropdownFilter),)
    search_fields = ("verdict__company__ticker",)

    @display(description="Ticker", ordering="verdict__company__ticker")
    def company_ticker(self, obj: VerdictOutcome) -> str:
        return obj.verdict.company.ticker

    @display(description="Veredicto", ordering="verdict__verdict")
    def verdict_level(self, obj: VerdictOutcome) -> str:
        return obj.verdict.verdict


@admin.register(ThesisTransition)
class ThesisTransitionAdmin(ReadOnlyModelAdmin):
    list_display = (
        "company_ticker",
        "from_state",
        "to_state",
        "reason",
        "created_at",
    )
    search_fields = ("outcome__verdict__company__ticker", "reason")
    ordering = ("-created_at",)

    @display(description="Ticker", ordering="outcome__verdict__company__ticker")
    def company_ticker(self, obj: ThesisTransition) -> str:
        return obj.outcome.verdict.company.ticker


@admin.register(DiscoveryQueue)
class DiscoveryQueueAdmin(ReadOnlyModelAdmin):
    list_display = (
        "company_ticker",
        "supplier_name",
        "centrality_score",
        "noise_score",
        "discovery_score",
        "status",
        "processed_at",
    )
    list_filter = (("status", ChoicesDropdownFilter),)
    search_fields = ("company__ticker", "supplier_name")
    ordering = ("-discovery_score", "-centrality_score", "-created_at")

    @display(description="Ticker", ordering="company__ticker")
    def company_ticker(self, obj: DiscoveryQueue) -> str:
        return obj.company.ticker
