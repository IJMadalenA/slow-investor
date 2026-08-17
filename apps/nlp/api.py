"""Endpoints REST del Radar Semántico NLP (Django-Ninja).

POST /api/v1/nlp/headlines — recibe titulares financieros desde n8n,
computa el Sentiment_Score con FinBERT (GPU local) y lo persiste.
"""

from __future__ import annotations

from django.http import HttpRequest
from ninja import Router
from ninja.errors import HttpError
from pydantic import BaseModel, Field, field_validator

from apps.filings.models import Company
from apps.nlp.models import CompanySentiment, Polarity
from apps.nlp.services.sentiment import FinBertSentimentEngine

router = Router(tags=["nlp"])


class HeadlinesIn(BaseModel):
    ticker: str = Field(min_length=1, max_length=16)
    headlines: list[str] = Field(min_length=1, max_length=100)

    @field_validator("ticker")
    @classmethod
    def normalize_ticker(cls, value: str) -> str:
        return value.upper().strip()

    @field_validator("headlines")
    @classmethod
    def non_empty_headlines(cls, value: list[str]) -> list[str]:
        cleaned = [h.strip() for h in value if h and h.strip()]
        if not cleaned:
            raise ValueError("headlines no puede estar vacío")
        return cleaned


class SentimentOut(BaseModel):
    ticker: str
    sentiment_score: float
    polarity: str
    confidence: float | None
    computed_at: str


def _to_polarity(score: float) -> str:
    if score >= 0.15:
        return Polarity.BULLISH
    if score <= -0.15:
        return Polarity.BEARISH
    return Polarity.NEUTRAL


@router.post("/nlp/headlines", response=SentimentOut)
def analyze_headlines(request: HttpRequest, payload: HeadlinesIn) -> SentimentOut:
    """Computa y persiste el sentimiento de los titulares de un ticker."""
    company = Company.objects.filter(ticker=payload.ticker).first()
    if company is None:
        raise HttpError(404, f"ticker no ingerido: {payload.ticker}")
    engine = FinBertSentimentEngine()
    try:
        score = engine.compute_sentiment(payload.headlines)
    except NotImplementedError:
        # Motor de inferencia GPU pendiente (F28 mañana): endpoint ya cableado.
        raise HttpError(501, "motor de inferencia FinBERT pendiente (F28)") from None
    sentiment = CompanySentiment.objects.create(
        company=company,
        sentiment_score=score,
        polarity=_to_polarity(score),
        headline_count=len(payload.headlines),
        source_data={"headlines": payload.headlines},
    )
    return SentimentOut(
        ticker=payload.ticker,
        sentiment_score=sentiment.sentiment_score,
        polarity=sentiment.polarity,
        confidence=sentiment.confidence,
        computed_at=sentiment.computed_at.isoformat(),
    )
