from django.db import models

from apps.core.models import TimeStampedUUIDModel


class Extraction(TimeStampedUUIDModel):
    """Un análisis LLM completo (business + risk) de un filing. Cada ejecución crea fila nueva."""

    company = models.ForeignKey(
        "filings.Company", on_delete=models.CASCADE, related_name="supply_extractions"
    )
    filing = models.ForeignKey(
        "filings.Filing", on_delete=models.CASCADE, related_name="supply_extractions"
    )
    model = models.CharField(max_length=64)
    status = models.CharField(max_length=16, default="ok")
    strategic_verdict = models.CharField(max_length=32, blank=True)
    verdict_rationale = models.TextField(blank=True)
    raw_response = models.JSONField(default=dict)

    class Meta:
        ordering = ["-created_at"]


class SupplierMention(TimeStampedUUIDModel):
    extraction = models.ForeignKey(
        Extraction, on_delete=models.CASCADE, related_name="supplier_mentions"
    )
    name = models.CharField(max_length=255)
    material_or_service = models.CharField(max_length=255, blank=True)
    evidence = models.TextField(blank=True)
    confidence = models.FloatField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["extraction", "name"], name="uniq_supplier_extraction_name"
            )
        ]


class CustomerMention(TimeStampedUUIDModel):
    extraction = models.ForeignKey(
        Extraction, on_delete=models.CASCADE, related_name="customer_mentions"
    )
    name = models.CharField(max_length=255)
    concentration_pct = models.FloatField(null=True, blank=True)
    evidence = models.TextField(blank=True)
    confidence = models.FloatField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["extraction", "name"], name="uniq_customer_extraction_name"
            )
        ]


class RiskMention(TimeStampedUUIDModel):
    extraction = models.ForeignKey(
        Extraction, on_delete=models.CASCADE, related_name="risk_mentions"
    )
    category = models.CharField(max_length=32)
    summary = models.TextField()
    severity = models.CharField(max_length=16, blank=True)
    evidence = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["extraction", "summary"], name="uniq_risk_extraction_summary"
            )
        ]
