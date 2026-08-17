"""Motor de sentimiento financiero (FinBERT) — scaffolding F28.

Inferencia en GPU local (Linux Mint, NVIDIA RTX 5070 Ti, 16 GB VRAM, CUDA).
Los imports de transformers/torch son LAZY dentro de los métodos: aún no
están instalados en el entorno (se añaden mañana junto con la inferencia).

Algoritmos a implementar (documentados como TODOs):

a) Decaimiento Temporal Exponencial (EMA):
   Cada titular recibe peso temporal `w = exp(-ln(2) * age_days / halflife_days)`.
   Halflife propuesto: 48 horas. Noticias viejas decaen exponencialmente y
   no pueden dominar el score agregado.

b) Ponderación por Volumen:
   Multiplicador de pánico/euforia por frecuencia de cobertura: un cluster de
   N titulares sobre el mismo tema en <24h amplifica la señal (más cobertura
   = más impacto en precio). Multiplicador propuesto: 1 + log1p(N_cluster).

c) Matriz Heurística (cruce con derivatives.py):
   Sentimiento Tóxico + FCF Masivo (>20B)  -> OPORTUNIDAD ASIMÉTRICA.
   Sentimiento Tóxico + Declive CAGR      -> TRAMPA DE VALOR CONFIRMADA.
   El cruce se implementa en derivatives.py como sentiment_flags() y
   refuerza los [SYSTEM FLAG] existentes del Quant Report.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

MODEL_NAME = "ProsusAI/finbert"
POSITIVE_LABEL = "positive"
NEGATIVE_LABEL = "negative"


class FinBertSentimentEngine:
    """Carga lazy del modelo FinBERT y scoring de titulares financieros.

    Mañana (inferencia GPU): torch>=2.x con CUDA 12 para RTX 5070 Ti 16GB.
    El modelo se carga UNA vez por proceso (patrón singleton) y se mueve a
    cuda con fp16 para caber holgado en 16 GB de VRAM.
    """

    def __init__(self, model_name: str = MODEL_NAME) -> None:
        self.model_name = model_name
        self._model: Any = None
        self._tokenizer: Any = None

    def load_model(self) -> None:
        """Carga AutoTokenizer + AutoModelForSequenceClassification en CUDA fp16.

        TODO (mañana): from transformers import AutoModelForSequenceClassification,
        AutoTokenizer; self._model.to("cuda").half(); self._model.eval().
        """
        raise NotImplementedError("inferencia GPU FinBERT: F28 pendiente")

    def score_headlines(self, headlines: list[str]) -> list[float]:
        """Logits FinBERT por titular, mapeados a [-1, 1] (positive/negative)."""
        raise NotImplementedError("inferencia GPU FinBERT: F28 pendiente")

    def decay_weight(self, published_at: datetime, *, halflife_days: float = 2.0) -> float:
        """a) Decaimiento temporal exponencial: peso de un titular según edad.

        w = exp(-ln(2) * age_days / halflife_days). Titulares de >1 semana
        pesan casi cero; halflife 48h por defecto.
        """
        raise NotImplementedError("decaimiento temporal: F28 pendiente")

    def volume_multiplier(self, headlines: list[str]) -> float:
        """b) Ponderación por volumen: multiplicador de pánico/euforia.

        Agrupa titulares por tema/cluster de <24h; multiplicador 1 + log1p(N)
        amplifica la señal cuando la cobertura es densa.
        """
        raise NotImplementedError("ponderación por volumen: F28 pendiente")

    def compute_sentiment(
        self,
        headlines: list[str],
        *,
        published_at: list[datetime] | None = None,
    ) -> float:
        """Score agregado en [-1, 1]: media ponderada (EMA temporal x volumen).

        Persiste CompanySentiment por ticker en la capa API, no aquí.
        """
        raise NotImplementedError("motor de sentimiento: F28 pendiente")
