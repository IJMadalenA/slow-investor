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
