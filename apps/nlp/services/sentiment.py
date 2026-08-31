"""Motor de sentimiento financiero (FinBERT) — capa de agregación Django.

La inferencia corre en el contenedor GPU (nlp_engine, POST /score): aquí solo
se orquestan los algoritmos heurísticos sobre los scores crudos:

a) Decaimiento Temporal Exponencial (EMA):
   w = exp(-ln(2) * age_days / halflife_days). Halflife 48h: noticias viejas
   decaen exponencialmente y no pueden dominar el score agregado.

b) Ponderación por Volumen:
   Multiplicador logarítmico por densidad de cobertura: un cluster de N
   titulares en una ventana de ±12h amplifica la señal (pánico/euforia).
   mult = 1 + log1p(N - 1).

c) Matriz Heurística (cruce con derivatives.py):
   Sentimiento Tóxico + FCF Masivo (>20B) -> OPORTUNIDAD ASIMÉTRICA.
   Sentimiento Tóxico + Declive CAGR      -> TRAMPA DE VALOR CONFIRMADA.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

import httpx
from django.conf import settings

ENGINE_TIMEOUT = 180.0  # primera carga del modelo + batch
HALFLIFE_DAYS = 2.0  # 48h
CLUSTER_WINDOW_HOURS = 12.0


def _engine_scores(headlines: list[str]) -> list[float]:
    """Scores crudos del motor GPU: polaridad lineal [-1, 1] por titular."""
    url = f"{settings.NLP_ENGINE_URL.rstrip('/')}/score"
    try:
        resp = httpx.post(url, json={"headlines": headlines}, timeout=ENGINE_TIMEOUT)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise httpx.HTTPError(f"motor NLP inaccesible en {url}: {exc}") from exc
    scores = resp.json().get("scores", [])
    if len(scores) != len(headlines):
        raise ValueError(f"motor devolvió {len(scores)} scores para {len(headlines)} titulares")
    return [float(s) for s in scores]


def decay_weight(published_at: datetime, *, halflife_days: float = HALFLIFE_DAYS) -> float:
    """a) Decaimiento temporal exponencial: peso de un titular según su edad."""
    now = datetime.now(UTC)
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=UTC)
    age_days = max((now - published_at).total_seconds() / 86_400.0, 0.0)
    return math.exp(-math.log(2) * age_days / halflife_days)


def volume_multiplier(index: int, published_at: list[datetime]) -> float:
    """b) Ponderación por volumen: densidad de cobertura en ventana ±12h."""
    anchor = published_at[index]
    neighbors = 0
    for other in published_at:
        if abs((anchor - other).total_seconds()) / 3600.0 <= CLUSTER_WINDOW_HOURS:
            neighbors += 1
    return 1.0 + math.log1p(max(neighbors - 1, 0))


def compute_sentiment(
    headlines: list[str],
    *,
    published_at: list[datetime] | None = None,
) -> float:
    """Score agregado en [-1, 1]: media ponderada (EMA temporal x volumen)."""
    scores = _engine_scores(headlines)
    if published_at is None or len(published_at) != len(headlines):
        weights = [1.0] * len(scores)
    else:
        weights = [
            decay_weight(ts) * volume_multiplier(i, published_at)
            for i, ts in enumerate(published_at)
        ]
    total = sum(weights)
    if total <= 0:
        return 0.0
    return sum(s * w for s, w in zip(scores, weights, strict=True)) / total


def to_polarity(score: float) -> str:
    """Umbral doctrinal de polaridad (compartido por API y radar V2)."""
    from apps.nlp.models import Polarity

    if score >= 0.15:
        return Polarity.BULLISH
    if score <= -0.15:
        return Polarity.BEARISH
    return Polarity.NEUTRAL


def persist_sentiment(
    company: Any, headlines: list[str], published_at: list[datetime] | None, score: float
) -> Any:
    """Persiste CompanySentiment (compartido por /nlp/headlines y radar V2)."""
    from apps.nlp.models import CompanySentiment

    return CompanySentiment.objects.create(
        company=company,
        sentiment_score=score,
        polarity=to_polarity(score),
        headline_count=len(headlines),
        source_data={
            "headlines": headlines,
            "published_at": [ts.isoformat() for ts in published_at] if published_at else [],
        },
    )
