from __future__ import annotations

import uuid

from django.db import models


class TimeStampedUUIDModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class IngestionRun(TimeStampedUUIDModel):
    """Resumen de una corrida de ensure_data (Fase 37.3: telemetría del embudo).

    Una fila por llamada: volúmenes exactos de éxito/fallo sin APM externo.
    """

    ticker = models.CharField(max_length=16)
    ok_steps = models.PositiveSmallIntegerField()
    total_steps = models.PositiveSmallIntegerField()
    corrupt_rejections = models.PositiveSmallIntegerField(default=0)
    errors = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "ingestion runs"


class SystemEvent(TimeStampedUUIDModel):
    """Registro auditable de sucesos del sistema (Fase 57, Bloque A).

    Un solo hogar para todo lo que el sistema juzga de sí mismo: transiciones
    de tesis, scorecard, errores de workflows, propuestas y hallazgos de
    descubrimiento. Append-only: la historia no se reescribe, se evalúa.

    Doctrina de borrado (Fase G, A-9): `company` usa SET_NULL — la historia
    auditable sobrevive a la empresa (SET_NULL preserva la fila con FK nula);
    `MarginAlert.company`, en cambio, es estado operativo perecedero y muere
    con la empresa (CASCADE). Ver MarginAlert para la contraparte.
    """

    class Kind(models.TextChoices):
        THESIS = "thesis"  # transición de máquina de estados de una tesis
        SCORE = "score"  # métricas de scorecard / outcome tracking
        ERROR = "error"  # fallo de workflow o ingesta
        PROPOSAL = "proposal"  # sugerencia no vinculante para el operador
        DISCOVERY = "discovery"  # hallazgo del radar proactivo (Bloque C)
        TACTICS = "tactics"  # pólizas tácticas: generación, aborto y STALE (Fase 58)
        RESTATEMENT = "restatement"  # restatement SEC detectado, historia congelada (Fase B)
        DISCOVERY_CYCLE = "discovery_cycle"  # telemetría inmutable del ciclo (Fase W)
        SWEEP = "sweep"  # telemetría del barrido S&P mensual (F62)
        LLM = "llm"  # gobernanza de la flota de modelos: compuertas del Juez (Fase LLM)

    company = models.ForeignKey(
        "filings.Company",
        on_delete=models.SET_NULL,
        related_name="system_events",
        null=True,
        blank=True,
    )
    kind = models.CharField(max_length=16, choices=Kind.choices)
    message = models.TextField()
    payload = models.JSONField(default=dict)
    # Huella causal (Fase 57-B): condiciones → hash estable. Mismas condiciones,
    # misma huella: jamás se re-propone, sea cual sea la cadencia. Cambian las
    # condiciones, cambia la huella y la propuesta vuelve a emitirse. UNIQUE
    # cierra la carrera check-then-create: dos procesos concurrentes no pueden
    # duplicar la propuesta (el segundo recibe IntegrityError y lo trata como
    # 'ya existe'). Los NULL (errores) no colisionan en Postgres.
    dedup_key = models.CharField(max_length=255, null=True, blank=True, unique=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["kind", "-created_at"])]

    def __str__(self) -> str:
        ticker = self.company.ticker if self.company else "—"
        return f"[{self.kind}] {ticker}: {self.message[:60]}"


class MarginAlert(TimeStampedUUIDModel):
    """Alerta del Vigilante de margen (Fase 49): cruce de umbral vs fair value.

    Anti-spam semanal: unique (company, kind, week_start) — re-cruzar el mismo
    umbral dentro de la semana no re-alerta. Una fila = una alerta enviada.

    Doctrina de borrado (Fase G, A-9): esta FK usa CASCADE a diferencia de
    `SystemEvent.company` (SET_NULL) — la alerta es estado OPERATIVO perecedero
    (anti-spam de la semana en curso): sin empresa viva no tiene sentido
    conservarla. SystemEvent es HISTORIA AUDITABLE: sobrevive a la empresa con
    la FK en NULL. Cada FK declara su naturaleza, no hay regla global.
    """

    class Kind(models.TextChoices):
        CHEAP = "cheap"
        OVERPAID = "overpaid"

    company = models.ForeignKey(
        "filings.Company", on_delete=models.CASCADE, related_name="margin_alerts"
    )
    kind = models.CharField(max_length=16, choices=Kind.choices)
    upside_pct = models.FloatField()
    week_start = models.DateField()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "kind", "week_start"],
                name="uniq_margin_alert_company_kind_week",
            )
        ]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.kind} {self.upside_pct:+.1f}%"
