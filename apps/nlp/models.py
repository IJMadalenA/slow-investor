"""Persistencia del Sentiment_Score por ticker (Radar Semántico, F28).

Una fila por cómputo: el historial permite ver la evolución del sentimiento
a lo largo del tiempo. El valor vigente de un ticker es el más reciente
(order_by("-computed_at").first()).
"""

from django.db import models

from apps.core.models import TimeStampedUUIDModel
from apps.filings.models import Company


class Polarity(models.TextChoices):
    BEARISH = "bearish", "Bearish"
    NEUTRAL = "neutral", "Neutral"
    BULLISH = "bullish", "Bullish"


class CompanySentiment(TimeStampedUUIDModel):
    """Sentiment_Score asociado a un ticker, calculado por FinBERT en GPU local.

    sentiment_score: media ponderada en [-1, 1] (negativo = bearish).
    source_data: titulares crudos de entrada (auditoría del cómputo).
    """

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="sentiments")
    sentiment_score = models.FloatField(default=0.0)
    polarity = models.CharField(max_length=16, choices=Polarity.choices, default=Polarity.NEUTRAL)
    confidence = models.FloatField(null=True, blank=True)
    headline_count = models.PositiveIntegerField(default=0)
    computed_at = models.DateTimeField(auto_now_add=True)
    source_data = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-computed_at"]

    def __str__(self) -> str:
        return f"{self.company.ticker}: {self.sentiment_score:.3f} ({self.polarity})"
