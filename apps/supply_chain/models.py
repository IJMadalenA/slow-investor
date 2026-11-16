from django.db import models

from apps.core.models import TimeStampedUUIDModel


class Extraction(TimeStampedUUIDModel):
    """Un análisis LLM completo (business + risk) de un filing. Cada ejecución crea fila nueva."""

    class Origin(models.TextChoices):
        WATCHLIST = "watchlist"  # análisis del watchlist vivo (mantenimiento semanal)
        DISCOVERY = "discovery"  # presupuesto propio del FEED del descubrimiento

    company = models.ForeignKey(
        "filings.Company", on_delete=models.CASCADE, related_name="supply_extractions"
    )
    filing = models.ForeignKey(
        "filings.Filing", on_delete=models.CASCADE, related_name="supply_extractions"
    )
    # Separación ontológica de presupuestos (decreto del operador): el FEED del
    # descubrimiento gasta SU cuota exclusiva y es contablemente ciego al gasto
    # del watchlist — la ignorancia mutua evita que un proceso estrangule al otro.
    origin = models.CharField(
        max_length=16,
        choices=Origin.choices,
        default=Origin.WATCHLIST,
        db_index=True,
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


class TribunalVerdict(TimeStampedUUIDModel):
    """Un veredicto del Tribunal con sus informes. Cada corrida crea fila nueva."""

    company = models.ForeignKey(
        "filings.Company", on_delete=models.CASCADE, related_name="tribunal_verdicts"
    )
    source = models.CharField(max_length=16)  # hunt | monitor | evaluate | calibrate
    verdict = models.CharField(max_length=32)  # escala oficial o UNPARSEABLE
    rationale = models.TextField()
    conclusion = models.TextField(
        blank=True
    )  # F53.A-bis: memo DECISIÓN/POR QUÉ/RIESGO/INVALIDACIÓN
    quant_report = models.TextField(blank=True)
    supply_report = models.TextField(blank=True)
    geopolitical_report = models.TextField(blank=True)
    devil_report = models.TextField(blank=True)
    model = models.CharField(max_length=64, blank=True)
    confidence = models.FloatField(null=True, blank=True)
    prompt_version = models.CharField(max_length=32, blank=True, default="")
    grounding_score = models.FloatField(null=True, blank=True)
    estimated_cost = models.DecimalField(max_digits=10, decimal_places=4, default=0)
    duration_ms = models.PositiveBigIntegerField(
        null=True, blank=True
    )  # F5.AC: tiempo real de la deliberación (para el reloj EVA congelado)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["company", "-created_at"])]


class VerdictOutcome(TimeStampedUUIDModel):
    """Resultado medido de un veredicto contra el mercado (Fase 40).

    Una fila por veredicto (idempotente por unique). Alpha = retorno del
    ticker menos retorno equal-weight del universo local en la misma ventana.
    HIT: BUY_LEVELS con alpha > 0, o SELL_LEVELS con alpha < 0 (el comité
    evitó underperformance real).
    """

    class Status(models.TextChoices):
        PENDING = "PENDING"
        MATURED = "MATURED"
        UNMEASURABLE = "UNMEASURABLE"

    class ThesisState(models.TextChoices):
        """Epistemología del veredicto (Fase 57): causalidad temporal y operativa.

        VIGENTE: dentro del horizonte y premisas intactas. CUMPLIDA: el precio
        cruzó el fair_value (convergencia con el valor intrínseco). VENCIDA:
        horizonte superado sin reconocimiento del mercado pero con fundamentales
        intactos (irracionalidad del mercado). INVALIDADA: corrupción empírica
        de las premisas originales (privatio boni del negocio).
        """

        VIGENTE = "VIGENTE"
        CUMPLIDA = "CUMPLIDA"
        VENCIDA = "VENCIDA"
        INVALIDADA = "INVALIDADA"

    class FastStatus(models.TextChoices):
        """Estado del fast-track (auditoría 2026-10-19): horizontes cortos
        (15/30/60/90d) medibles HOY con el precio ya en DB, en paralelo al
        horizonte canónico de 6m — sin tocarlo."""

        PENDING = "PENDING"
        MATURED = "MATURED"
        UNMEASURABLE = "UNMEASURABLE"

    verdict = models.OneToOneField(
        TribunalVerdict, on_delete=models.CASCADE, related_name="outcome"
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    thesis_state = models.CharField(
        max_length=16, choices=ThesisState.choices, default=ThesisState.VIGENTE
    )
    premise_snapshot = models.JSONField(null=True, blank=True)
    base_date = models.DateField(null=True, blank=True)
    final_date = models.DateField(null=True, blank=True)
    base_price = models.FloatField(null=True, blank=True)
    final_price = models.FloatField(null=True, blank=True)
    ticker_return_pct = models.FloatField(null=True, blank=True)
    market_return_pct = models.FloatField(null=True, blank=True)
    alpha_pct = models.FloatField(null=True, blank=True)
    # Fast-track (auditoría 2026-10-19): medición retroactiva a horizontes
    # cortos. fast_results: {"15": {base_date, base_price, final_date,
    # final_price, ticker_return_pct, market_return_pct, alpha_pct}, "30": ...}.
    fast_status = models.CharField(
        max_length=16, choices=FastStatus.choices, default=FastStatus.PENDING
    )
    fast_results = models.JSONField(default=dict)
    benchmark_symbol = models.CharField(max_length=16, blank=True, default="equal_weight")
    horizon_days = models.PositiveSmallIntegerField(null=True, blank=True)
    strategy_version = models.CharField(max_length=16, blank=True, default="")
    feature_snapshot = models.JSONField(null=True, blank=True)
    prompt_version = models.CharField(max_length=32, blank=True, default="")

    def __str__(self) -> str:
        return f"{self.verdict.company.ticker} {self.verdict.verdict} alpha={self.alpha_pct}"


class ThesisTransition(TimeStampedUUIDModel):
    """Salto de estado de una tesis (Fase 57). Append-only: jamás se edita.

    La historia del veredicto no se reescribe: cada transición es una fila
    nueva con su texto causal y la evidencia numérica que la sustenta.
    """

    outcome = models.ForeignKey(
        VerdictOutcome,
        on_delete=models.PROTECT,
        related_name="transitions",
    )
    from_state = models.CharField(max_length=16)
    to_state = models.CharField(max_length=16)
    reason = models.TextField()
    evidence = models.JSONField(default=dict)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.outcome.verdict.company.ticker} {self.from_state}→{self.to_state}"


class DiscoveryQueue(TimeStampedUUIDModel):
    """Cola de descubrimiento proactivo (Fase 57, Bloque C).

    Empresas que el radar de centralidad encontró como cuellos de botella
    sistémicos (proveedor de múltiples clientes) con fundamentales sólidos y
    bajo ruido mediático. Idempotente por empresa (OneToOne): re-escanear el
    grafo jamás duplica ni re-encola.
    """

    class Status(models.TextChoices):
        PENDING = "PENDING"  # en cola, pendiente de deliberación del Tribunal
        EVALUATED = "EVALUATED"  # el Tribunal emitió veredicto (cualquiera)
        REJECTED = "REJECTED"  # fallo técnico: ingesta o Tribunal fallaron

    company = models.OneToOneField(
        "filings.Company", on_delete=models.CASCADE, related_name="discovery_queue_entry"
    )
    supplier_name = models.CharField(max_length=255)
    centrality_score = models.PositiveSmallIntegerField()
    noise_score = models.PositiveSmallIntegerField(default=0)
    # Jerarquía (F57-Bis): puntuación determinista centralidad+FCF+apalancamiento+
    # silencio. Ordena el consumo de la cola y el top-5 semanal; jamás es un veredicto.
    discovery_score = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    detail = models.JSONField(default=dict)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-discovery_score", "-centrality_score", "-created_at"]

    def __str__(self) -> str:
        return f"{self.company.ticker} [{self.status}] centralidad={self.centrality_score}"
