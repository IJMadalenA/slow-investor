"""Modelo de ejecución táctica (Fase 58, Risk-First).

Un TradeBlueprint es la materialización matemática de un veredicto BUY
vigente: riesgo primero (ATR → SL inmutable), tamaño como consecuencia de la
distancia al stop, y el techo teleológico del fair_value fundamental.

Doctrina: la fila solo existe si la operación sobrevivió a TODAS las leyes
(GENERATED). Los abortos se registran en SystemEvent, no como filas — un
blueprint abortado no es una póliza, es una decisión denegada. La historia
del porqué vive en el ledger de eventos.
"""

from django.db import models

from apps.core.models import TimeStampedUUIDModel
from apps.supply_chain.models import VerdictOutcome


class TradeBlueprint(TimeStampedUUIDModel):
    """Póliza de riesgo inquebrantable para un veredicto BUY vigente (Fase 58).

    Todos los campos monetarios son Decimal y se congelan al generar: el SL es
    irrevocable (jamás se aleja en contra de la posición) y el TP jamás supera
    el fair_value del Tribunal (Cruce Teleológico).
    """

    class Status(models.TextChoices):
        GENERATED = "GENERATED"
        STALE = "STALE"

    class OrderStatus(models.TextChoices):
        PLACED = "PLACED"
        FILLED = "FILLED"
        CANCELLED = "CANCELLED"
        REJECTED = "REJECTED"

    class TIF(models.TextChoices):
        DAY = "DAY"
        GTC = "GTC"

    outcome = models.OneToOneField(
        VerdictOutcome, on_delete=models.PROTECT, related_name="trade_blueprint"
    )

    # --- insumos congelados (snapshot del cálculo) ---
    atr_value = models.DecimalField(max_digits=10, decimal_places=4)
    atr_period = models.PositiveSmallIntegerField(default=14)
    atr_multiple = models.DecimalField(max_digits=4, decimal_places=2)
    entry_price = models.DecimalField(max_digits=12, decimal_places=4)
    fair_value_price = models.DecimalField(max_digits=12, decimal_places=4)
    equity_value = models.DecimalField(max_digits=14, decimal_places=2)
    risk_pct = models.DecimalField(max_digits=4, decimal_places=2)

    # --- derivados del riesgo (el tamaño es consecuencia del stop) ---
    sl_price = models.DecimalField(max_digits=12, decimal_places=4)
    stop_distance = models.DecimalField(max_digits=12, decimal_places=4)
    tp_price = models.DecimalField(max_digits=12, decimal_places=4)
    shares = models.PositiveIntegerField()
    capital_at_risk = models.DecimalField(max_digits=14, decimal_places=2)
    position_value = models.DecimalField(max_digits=14, decimal_places=2)

    # --- microestructura: LIMIT para entrar, OCO GTC para la protección ---
    order_type = models.CharField(max_length=8, default="LIMIT")
    limit_price = models.DecimalField(max_digits=12, decimal_places=4)
    entry_tif = models.CharField(max_length=3, choices=TIF.choices, default=TIF.DAY)
    oco_tif = models.CharField(max_length=3, choices=TIF.choices, default=TIF.GTC)
    oco_spec = models.JSONField(default=dict)

    status = models.CharField(max_length=12, choices=Status.choices, default=Status.GENERATED)
    order_status = models.CharField(
        max_length=12, choices=OrderStatus.choices, null=True, blank=True
    )

    class Meta:
        constraints = [
            # SL estrictamente bajo la entrada: la póliza no se negocia.
            models.CheckConstraint(
                condition=models.Q(sl_price__lt=models.F("entry_price")),
                name="tactics_sl_below_entry",
            ),
            models.CheckConstraint(
                condition=models.Q(stop_distance__gt=0), name="tactics_stop_positive"
            ),
            # TP al menos en la entrada y jamás sobre el techo fundamental.
            models.CheckConstraint(
                condition=models.Q(tp_price__gte=models.F("entry_price")),
                name="tactics_tp_above_entry",
            ),
            models.CheckConstraint(
                condition=models.Q(tp_price__lte=models.F("fair_value_price")),
                name="tactics_tp_respects_fair_value",
            ),
            models.CheckConstraint(
                condition=models.Q(shares__gte=1), name="tactics_shares_positive"
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.outcome.verdict.company.ticker} {self.shares}x{self.entry_price}"
            f" SL={self.sl_price} TP={self.tp_price} ({self.status})"
        )
