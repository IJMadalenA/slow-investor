"""Estados financieros XBRL (SEC) y ontología del valor intrínseco (Fase 59).

Idempotencia por unique constraints a nivel DB: re-ingestar nunca duplica filas.
"""

from django.db import models

from apps.core.models import TimeStampedUUIDModel
from apps.filings.models import Company


class Statement(TimeStampedUUIDModel):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="statements")
    statement_type = models.CharField(max_length=16)
    period_end = models.DateField()
    filed_date = models.DateField(null=True, blank=True)
    fiscal_year = models.IntegerField(null=True, blank=True)
    fiscal_period = models.CharField(max_length=8, blank=True, default="")
    currency = models.CharField(max_length=8, blank=True, default="")
    data = models.JSONField(default=dict)

    class Meta:
        ordering = ["-period_end"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "period_end", "statement_type"],
                name="uniq_statement_company_period_type",
            )
        ]
        indexes = [
            models.Index(fields=["company", "period_end"]),
            models.Index(fields=["company", "filed_date"]),
        ]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.statement_type} {self.period_end}"


class ValuationFact(TimeStampedUUIDModel):
    """Ontología del valor intrínseco (Fase 59): facts crudos + ancla calculada.

    Una fila por período FY común de una empresa (unique company+period_end).
    Los FACTS se congelan al ingerir (get_or_create: la historia no se
    reescribe); los CAMPOS CALCULADOS (dcf/graham/fair_value) son
    reprocesables por corrida. fair_value = min(modelos válidos): el ancla
    más prudente gana. Todo Decimal: es dinero que dimensiona posiciones.
    """

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="valuation_facts")
    period_end = models.DateField()
    currency = models.CharField(max_length=8, blank=True, default="")
    source = models.CharField(max_length=32, default="statement_projection")

    # --- facts crudos (XBRL sin ajustes corporativos) ---
    operating_cash_flow = models.DecimalField(
        max_digits=20, decimal_places=4, null=True, blank=True
    )
    capex = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    net_debt = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    shares_outstanding_diluted = models.DecimalField(
        max_digits=20, decimal_places=4, null=True, blank=True
    )
    eps_diluted = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    tangible_book_value = models.DecimalField(
        max_digits=20, decimal_places=4, null=True, blank=True
    )
    fcf = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)

    # --- anclas calculadas (reprocesables) ---
    dcf_value = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    graham_value = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    fair_value = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    model_used = models.CharField(max_length=16, blank=True, default="")
    warnings = models.JSONField(default=list)

    class Meta:
        ordering = ["-period_end"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "period_end"], name="uniq_valuation_fact_company_period"
            ),
            models.CheckConstraint(
                condition=models.Q(fair_value__isnull=True) | models.Q(fair_value__gt=0),
                name="valuation_fact_fair_value_positive",
            ),
        ]
        indexes = [models.Index(fields=["company", "-period_end"])]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.period_end} fair={self.fair_value} ({self.model_used})"
