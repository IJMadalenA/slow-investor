"""Tests del Radar Semántico NLP (F28 scaffolding)."""

import pytest

from apps.filings.models import Company
from apps.nlp.models import CompanySentiment, Polarity


@pytest.mark.django_db
def test_company_sentiment_persists_score_history(db) -> None:
    company = Company.objects.create(ticker="AAPL")
    first = CompanySentiment.objects.create(
        company=company, sentiment_score=0.42, polarity=Polarity.BULLISH, headline_count=3
    )
    second = CompanySentiment.objects.create(
        company=company, sentiment_score=-0.18, polarity=Polarity.BEARISH, headline_count=5
    )
    latest = CompanySentiment.objects.filter(company=company).first()
    assert latest == second
    assert first.polarity == Polarity.BULLISH
    assert latest.sentiment_score == pytest.approx(-0.18)


@pytest.mark.django_db
def test_nlp_headlines_endpoint_501_until_inference_ready(client) -> None:
    Company.objects.create(ticker="AAPL")
    resp = client.post(
        "/api/v1/nlp/headlines",
        data={"ticker": "aapl", "headlines": ["Apple beats earnings estimates"]},
        content_type="application/json",
    )
    assert resp.status_code == 501


@pytest.mark.django_db
def test_nlp_headlines_endpoint_404_unknown_ticker(client) -> None:
    resp = client.post(
        "/api/v1/nlp/headlines",
        data={"ticker": "NOPE", "headlines": ["whatever"]},
        content_type="application/json",
    )
    assert resp.status_code == 404
