"""Modelos del portfolio de posiciones.

Posiciones SOLO LECTURA desde Django: las filas las inyecta el usuario
manualmente desde NocoDB (compras fraccionadas, múltiples lotes por
ticker — Dollar Cost Averaging). Por diseño no hay unique constraint
por ticker y no existen endpoints de escritura.
"""

from django.db import models

from apps.core.models import TimeStampedUUIDModel


class Position(TimeStampedUUIDModel):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE"
        CLOSED = "CLOSED"

    company = models.ForeignKey(
        "filings.Company",
        on_delete=models.CASCADE,
        related_name="positions",
    )
    average_buy_price = models.DecimalField(max_digits=12, decimal_places=4)
    shares = models.DecimalField(max_digits=12, decimal_places=4)
    entry_date = models.DateField()
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.ACTIVE,
    )

    class Meta:
        ordering = ["-entry_date"]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.shares}@{self.average_buy_price} ({self.status})"
