"""Estados financieros XBRL (SEC).

Idempotencia por unique constraint (company, period_end, statement_type).
"""

from django.db import models

from apps.core.models import TimeStampedUUIDModel
from apps.filings.models import Company


class Statement(TimeStampedUUIDModel):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="statements")
    statement_type = models.CharField(max_length=16)
    period_end = models.DateField()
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
        indexes = [models.Index(fields=["company", "period_end"])]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.statement_type} {self.period_end}"
