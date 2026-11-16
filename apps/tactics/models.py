"""Modelo de ejecución táctica (Fase 58, Risk-First).

Un TradeBlueprint es la materialización matemática de un veredicto BUY
vigente: riesgo primero (ATR → SL inmutable), tamaño como consecuencia de la
distancia al stop, y el techo teleológico del fair_value fundamental.

Doctrina: la fila solo existe si la operación sobrevivió a TODAS las leyes
(GENERATED). Los abortos se registran en SystemEvent, no como filas — un
blueprint abortado no es una póliza, es una decisión denegada. La historia
del porqué vive en el ledger de eventos.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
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
        # Fase O: LIMIT de reposo colocado sin llenar (limit_price < cierre).
        # No consume heat ni cap del nivel — es intención, no exposición.
        RESTING = "RESTING"
        STALE = "STALE"

    class OrderStatus(models.TextChoices):
        PLACED = "PLACED"
        FILLED = "FILLED"
        CANCELLED = "CANCELLED"
        REJECTED = "REJECTED"

    # Fase D (D-1, Guardián de Ejecución): máquina de estados INMUTABLE.
    # Desde el vacío se registra la realidad o se anula; PLACED evoluciona;
    # FILLED/CANCELLED/REJECTED son terminales — un error del operador se
    # documenta en SystemEvent, jamás se reescribe la historia de la orden.
    ALLOWED_ORDER_TRANSITIONS: dict[str | None, frozenset[str]] = {
        None: frozenset({"PLACED", "CANCELLED", "REJECTED"}),
        OrderStatus.PLACED: frozenset({"FILLED", "CANCELLED", "REJECTED"}),
        OrderStatus.FILLED: frozenset(),
        OrderStatus.CANCELLED: frozenset(),
        OrderStatus.REJECTED: frozenset(),
    }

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
    strategy_version = models.CharField(max_length=16, default="v1")
    order_status = models.CharField(
        max_length=12, choices=OrderStatus.choices, null=True, blank=True
    )

    # --- trazabilidad del broker (Fase A.1, adapter Alpaca paper) ---
    # La máquina de estados de arriba gobierna el ciclo; broker_status guarda
    # el estado crudo de Alpaca (audit fiel sin inventar estados).
    broker_order_id = models.UUIDField(null=True, blank=True, unique=True)
    client_order_id = models.UUIDField(null=True, blank=True, unique=True)
    broker_oco_order_id = models.UUIDField(null=True, blank=True, unique=True)
    broker_status = models.CharField(max_length=32, null=True, blank=True)
    broker_filled_qty = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    broker_filled_avg_price = models.DecimalField(
        max_digits=12, decimal_places=4, null=True, blank=True
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    # --- ciclo de vida del OCO (Fase A.2: el Vigía) ---
    broker_oco_status = models.CharField(max_length=32, null=True, blank=True)
    oco_resolved_at = models.DateTimeField(null=True, blank=True)
    exit_price = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    exit_kind = models.CharField(max_length=2, null=True, blank=True)  # TP | SL
    # B.2 — Conciencia de Cartera: el lote real en Position (la materia
    # actuada). SET_NULL: borrar el lote jamás muere la póliza (la forma).
    position = models.ForeignKey(
        "portfolio.Position",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="blueprints",
    )

    class Meta:
        constraints = [
            # B.4: la ley de PLANIFICACIÓN (SL < entrada, TP <= FV) evolucionó
            # a la ley geométrica universal del escudo — el trinquete dinámico
            # mueve el SL POR ENCIMA de la entrada y expande el TP MAS ALLA del
            # fair value en ganadores (decreto: las ganancias se dejan correr).
            # Sus leyes vivas: Ley 3 del sizing (generación) y el trinquete
            # (vida). Lo inmutable en DB es la geometría del escudo.
            models.CheckConstraint(
                condition=models.Q(sl_price__lt=models.F("tp_price")),
                name="tactics_sl_below_tp",
            ),
            models.CheckConstraint(
                condition=models.Q(stop_distance__gt=0), name="tactics_stop_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(tp_price__gte=models.F("entry_price")),
                name="tactics_tp_above_entry",
            ),
            models.CheckConstraint(
                condition=models.Q(shares__gte=1), name="tactics_shares_positive"
            ),
        ]

    @property
    def market_price(self) -> Decimal | None:
        """Último cierre conocido de la acción (None sin precios: jamás inventado).

        DailyPrice.close vive como float en DB — la frontera del modelo lo
        sube a Decimal (disciplina de la casa: todo dinero que sale del
        blueprint es Decimal).
        """
        from apps.market.services.prices import latest_price

        row = latest_price(self.outcome.verdict.company.ticker)
        if row is None or row.close is None:
            return None
        return Decimal(str(row.close))

    @property
    def gap_to_entry_pct(self) -> Decimal | None:
        """Brecha mercado vs entrada en % (Fase N-Deep, petición del operador).

        Negativo: lo que debe CAER el precio para alcanzar el LIMIT. Positivo:
        el mercado ya cotiza bajo la entrada (orden comprable). None sin
        precio de mercado.
        """
        price = self.market_price
        if price is None or price <= 0:
            return None
        entry = self.limit_price if self.status == self.Status.RESTING else self.entry_price
        return ((entry - price) / price * Decimal("100")).quantize(Decimal("0.1"))

    @property
    def get_human_summary(self) -> str:
        """Fase Z: la tesis de ejecución en lenguaje humano, directa y exacta.

        La entrada hablada es el LIMIT de reposo cuando la orden espera
        (RESTING) y el precio de mercado cuando ya se da (GENERATED). El
        {atr_percentage} es lo que representa 1 ATR sobre esa entrada.
        """
        entry = self.limit_price if self.status == self.Status.RESTING else self.entry_price
        atr_pct = (self.atr_value / entry * Decimal("100")).quantize(Decimal("0.1"))
        return (
            f"Compra {self.outcome.verdict.company.ticker} a {entry:.2f}. "
            f"Asumimos una fluctuación del {atr_pct}%; "
            f"si baja a {self.sl_price:.2f} mínimo, retiras para no perder más "
            f"y si sube a {self.tp_price:.2f} máximos, retiras para no arriesgar "
            f"las ganancias."
        )

    def clean(self) -> None:
        """Máquina de estados del order_status (Fase D, D-1).

        Solo gobierna CAMBIOS sobre filas existentes: la creación (order_status
        null) es estado legítimo. Una póliza STALE tiene el order_status
        congelado: la póliza muerta no se negocia.
        """
        if self.pk is None:
            return
        old = type(self)
        row = old.objects.filter(pk=self.pk).values_list("order_status", "status").first()
        if row is None:
            return
        old_order, old_row_status = row
        if self.order_status == old_order:
            return
        if old_row_status == self.Status.STALE:
            raise ValidationError(
                "póliza STALE: el order_status está congelado (la póliza muerta no se negocia)"
            )
        allowed = self.ALLOWED_ORDER_TRANSITIONS.get(old_order, frozenset())
        if self.order_status not in allowed:
            raise ValidationError(
                f"transición prohibida: {old_order or 'vacío'} → {self.order_status or 'vacío'} "
                f"(permitidas: {sorted(allowed) or 'ninguna — estado terminal'})"
            )

    def __str__(self) -> str:
        return (
            f"{self.outcome.verdict.company.ticker} {self.shares}x{self.entry_price}"
            f" SL={self.sl_price} TP={self.tp_price} ({self.status})"
        )


class TradeAutopsy(TimeStampedUUIDModel):
    """Autopsia de un cierre (auditoría 2026-10-19): ¿por qué murió la póliza?

    MAE/MFE desde la entrada y clasificación del SL con ventana contrafactual
    de 10 y 20 sesiones tras el toque: ¿el precio rozó el stop y luego alcanzó
    el TP o +10% (stop_estrecho), evitó una caída mayor (correcto), o nunca
    recuperó (tesis_rota)? Doble ventana porque una sola puede invertir el
    diagnóstico (el falseamiento invierte la fase de refinamiento).
    """

    class Classification(models.TextChoices):
        STOP_ESTRECHO = "stop_estrecho"
        TESIS_ROTA = "tesis_rota"
        CORRECTO = "correcto"
        TP = "tp"  # salida por TP: no hay qué autopsiar
        SIN_BLUEPRINT = "sin_blueprint"
        SIN_DATOS = "sin_datos"  # sin precios suficientes tras el toque

    position = models.OneToOneField(
        "portfolio.Position", on_delete=models.CASCADE, related_name="autopsy"
    )
    company = models.ForeignKey(
        "filings.Company", on_delete=models.CASCADE, related_name="trade_autopsies"
    )
    exit_kind = models.CharField(max_length=8, blank=True)
    exit_price = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    mae_pct = models.FloatField(null=True, blank=True)
    mfe_pct = models.FloatField(null=True, blank=True)
    windows = models.JSONField(default=dict)  # {"10": {...}, "20": {...}}
    classification = models.CharField(
        max_length=16, choices=Classification.choices, default=Classification.SIN_BLUEPRINT
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.classification} MAE {self.mae_pct}%"


class ShadowTrade(TimeStampedUUIDModel):
    """Trade hipotético v2: señal, entrada al open siguiente, salida simulada.

    No toca el broker. La señal es una fila real del Tribunal; el trade es la
    decisión v2 (gate, sizing y salidas) que se habría tomado con esa señal.
    """

    class Status(models.TextChoices):
        OPEN = "OPEN"
        CLOSED = "CLOSED"

    class ExitKind(models.TextChoices):
        SL = "SL"
        TP = "TP"
        TIME = "TIME"
        MANUAL = "MANUAL"

    class Mode(models.TextChoices):
        RETRO = "RETRO"
        LIVE = "LIVE"

    verdict = models.ForeignKey(
        "supply_chain.TribunalVerdict", on_delete=models.PROTECT, related_name="shadow_trades"
    )
    company = models.ForeignKey(
        "filings.Company", on_delete=models.PROTECT, related_name="shadow_trades"
    )
    strategy_version = models.CharField(max_length=16, default="v2")
    signal_version = models.CharField(max_length=16, default="v1")
    mode = models.CharField(max_length=8, choices=Mode.choices, default=Mode.LIVE)
    signal_date = models.DateField()
    score = models.FloatField(null=True, blank=True)
    gate_reasons = models.JSONField(default=list)
    feature_snapshot = models.JSONField(default=dict)
    entry_date = models.DateField()
    entry_price = models.DecimalField(max_digits=12, decimal_places=4)
    shares = models.DecimalField(max_digits=12, decimal_places=4)
    notional = models.DecimalField(max_digits=14, decimal_places=2)
    stop_price = models.DecimalField(max_digits=12, decimal_places=4)
    tp_price = models.DecimalField(max_digits=12, decimal_places=4)
    trail_after = models.DecimalField(max_digits=12, decimal_places=4)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    exit_date = models.DateField(null=True, blank=True)
    exit_price = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    exit_kind = models.CharField(max_length=8, choices=ExitKind.choices, null=True, blank=True)
    pnl_pct = models.FloatField(null=True, blank=True)
    benchmark_symbol = models.CharField(max_length=16, default="SPY")
    benchmark_return_pct = models.FloatField(null=True, blank=True)
    alpha_pct = models.FloatField(null=True, blank=True)
    mfe_pct = models.FloatField(null=True, blank=True)
    mae_pct = models.FloatField(null=True, blank=True)
    days_held = models.PositiveSmallIntegerField(null=True, blank=True)
    meta = models.JSONField(default=dict)

    class Meta:
        ordering = ["-signal_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["verdict", "strategy_version", "mode"],
                name="uniq_shadow_verdict_version_mode",
            )
        ]

    def __str__(self) -> str:
        return f"{self.company.ticker} shadow {self.strategy_version} ({self.status})"
