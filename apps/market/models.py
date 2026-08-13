from django.db import models

from apps.core.models import TimeStampedUUIDModel
from apps.filings.models import Company


class DailyPrice(TimeStampedUUIDModel):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="daily_prices")
    trade_date = models.DateField()
    open = models.FloatField(null=True, blank=True)
    high = models.FloatField(null=True, blank=True)
    low = models.FloatField(null=True, blank=True)
    close = models.FloatField(null=True, blank=True)
    volume = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["-trade_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "trade_date"], name="uniq_price_company_date"
            )
        ]
        indexes = [models.Index(fields=["company", "trade_date"])]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.trade_date}"
