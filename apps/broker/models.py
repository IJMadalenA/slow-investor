"""Modelos del brazo de ejecución (Fase A.1): trazabilidad de fills Alpaca.

La idempotencia del circuito de vuelta vive aquí: alpaca_activity_id es
único — re-procesar el mismo lote del broker jamás duplica efectos.
"""

from __future__ import annotations

from django.db import models

from apps.core.models import TimeStampedUUIDModel


class BrokerFillEvent(TimeStampedUUIDModel):
    """Un fill (o fill parcial) real reportado por el broker.

    La llave de dedup es el id de actividad de Alpaca (formato
    '<timestamp>::<uuid>'): el sync puede correr 100 veces, el mismo fill
    se registra una sola vez.
    """

    blueprint = models.ForeignKey(
        "tactics.TradeBlueprint", on_delete=models.PROTECT, related_name="fill_events"
    )
    alpaca_activity_id = models.CharField(max_length=128, unique=True)
    order_id = models.UUIDField()
    side = models.CharField(max_length=8)
    qty = models.DecimalField(max_digits=12, decimal_places=4)
    price = models.DecimalField(max_digits=12, decimal_places=4)
    cum_qty = models.DecimalField(max_digits=12, decimal_places=4)
    occurred_at = models.DateTimeField()
    raw = models.JSONField(default=dict)

    class Meta:
        ordering = ["-occurred_at"]

    def __str__(self) -> str:
        return f"{self.blueprint} fill {self.qty}@{self.price} ({self.alpaca_activity_id})"
