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
        indexes = [
            models.Index(fields=["company", "trade_date"]),
            # benchmark_return equal-weight filtra por fecha SIN company: sin
            # este índice cada pareja (base, final) es un seq scan de ~1M filas
            # (auditoría 2026-10-19: el backfill tardaba 10-60 min).
            models.Index(fields=["trade_date"]),
        ]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.trade_date}"


class DividendPayment(TimeStampedUUIDModel):
    """Pago de dividendo por fecha ex-dividendo (Fase 45: columna vertebral).

    Amount per-share split-adjusted (convención del proveedor). Idempotente
    por (company, ex_date), igual que DailyPrice.
    """

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="dividends")
    ex_date = models.DateField()
    amount = models.FloatField()

    class Meta:
        ordering = ["-ex_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "ex_date"], name="uniq_dividend_company_exdate"
            )
        ]
        indexes = [models.Index(fields=["company", "-ex_date"])]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.ex_date} {self.amount}"


class SweepSurvivor(TimeStampedUUIDModel):
    """Superviviente del firewall en una barrida (F42/F47): joya consultable.

    Persiste lo que antes vivía solo en JSONL efímero. Unique
    (company, swept_at): re-barridas del mismo día actualizan, no duplican.
    """

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="sweep_survivors")
    swept_at = models.DateField()
    fcf_yield = models.FloatField(null=True, blank=True)
    debt_to_equity = models.FloatField(null=True, blank=True)
    revenue_growth = models.FloatField(null=True, blank=True)
    gross_margin = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["-swept_at", "-fcf_yield"]
        constraints = [
            models.UniqueConstraint(fields=["company", "swept_at"], name="uniq_sweep_company_day")
        ]
        indexes = [models.Index(fields=["-swept_at"])]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.swept_at} FCF={self.fcf_yield}"
