"""Endpoints REST del Radar Semántico NLP (Django-Ninja).

POST /api/v1/nlp/headlines — recibe titulares financieros desde n8n con sus
fechas de publicación, computa el Sentiment_Score (FinBERT GPU + EMA +
volumen) y lo persiste en CompanySentiment.
"""

from __future__ import annotations

import logging
from datetime import datetime

from django.http import HttpRequest
from ninja import Router
from ninja.errors import HttpError
from pydantic import BaseModel, Field, field_validator, model_validator

from apps.filings.models import Company
from apps.nlp.services.sentiment import compute_sentiment, persist_sentiment

logger = logging.getLogger(__name__)

router = Router(tags=["nlp"])


class HeadlinesIn(BaseModel):
    ticker: str = Field(min_length=1, max_length=16)
    headlines: list[str] = Field(min_length=1, max_length=100)
    published_at: list[datetime] | None = None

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

    @model_validator(mode="after")
    def check_dates_match(self) -> HeadlinesIn:
        if self.published_at is not None and len(self.published_at) != len(self.headlines):
            raise ValueError("published_at debe tener una fecha por titular")
        return self


class RadarScanOut(BaseModel):
    universe_total: int
    processed: int
    analyzed: int
    skipped_no_headlines: int
    failed: int
    failed_tickers: list[str]
    duration_seconds: float


class SentimentOut(BaseModel):
    ticker: str
    sentiment_score: float
    polarity: str
    confidence: float | None
    computed_at: str


@router.post("/nlp/radar-scan", response=RadarScanOut)
def radar_scan(request: HttpRequest) -> RadarScanOut:
    """Ciclo completo del Radar Semántico V2: universo activo → RSS Yahoo →
    filtro 48h → FinBERT → persistencia. Single-flight propio; nunca lanza
    (fallos por ticker → stats). n8n (WF 5) solo dispara este POST."""
    from apps.nlp.services.radar import scan_universe

    try:
        return RadarScanOut(**scan_universe())
    except Exception as exc:
        logger.exception("radar-scan falló")
        raise HttpError(500, f"radar-scan falló: {exc}") from exc


@router.post("/nlp/headlines", response=SentimentOut)
def analyze_headlines(request: HttpRequest, payload: HeadlinesIn) -> SentimentOut:
    """Computa y persiste el sentimiento de los titulares de un ticker."""
    company = Company.objects.filter(ticker=payload.ticker).first()
    if company is None:
        raise HttpError(404, f"ticker no ingerido: {payload.ticker}")
    try:
        score = compute_sentiment(payload.headlines, published_at=payload.published_at)
    except Exception as exc:
        raise HttpError(502, f"motor de sentimiento no disponible: {exc}") from exc
    sentiment = persist_sentiment(company, payload.headlines, payload.published_at, score)
    return SentimentOut(
        ticker=payload.ticker,
        sentiment_score=sentiment.sentiment_score,
        polarity=sentiment.polarity,
        confidence=sentiment.confidence,
        computed_at=sentiment.computed_at.isoformat(),
    )
