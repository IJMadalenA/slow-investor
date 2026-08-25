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


class MarginAlert(TimeStampedUUIDModel):
    """Alerta del Vigilante de margen (Fase 49): cruce de umbral vs fair value.

    Anti-spam semanal: unique (company, kind, week_start) — re-cruzar el mismo
    umbral dentro de la semana no re-alerta. Una fila = una alerta enviada.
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
