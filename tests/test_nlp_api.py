"""Tests del Radar Semántico NLP (F28)."""

import httpx
import pytest
import respx
from django.test import override_settings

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
def test_nlp_headlines_endpoint_404_unknown_ticker(client) -> None:
    resp = client.post(
        "/api/v1/nlp/headlines",
        data={"ticker": "NOPE", "headlines": ["whatever"]},
        content_type="application/json",
    )
    assert resp.status_code == 404


@pytest.mark.django_db
@override_settings(NLP_ENGINE_URL="http://nlp.test")
def test_nlp_headlines_persists_sentiment(client) -> None:
    Company.objects.create(ticker="AAPL")
    with respx.mock(base_url="http://nlp.test") as router:
        router.post("/score").mock(return_value=httpx.Response(200, json={"scores": [0.6, -0.2]}))
        resp = client.post(
            "/api/v1/nlp/headlines",
            data={
                "ticker": "aapl",
                "headlines": ["Apple beats estimates", "Apple loses market share"],
            },
            content_type="application/json",
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ticker"] == "AAPL"
    assert body["sentiment_score"] == pytest.approx(0.2)
    assert body["polarity"] == "bullish"
    sentiment = CompanySentiment.objects.get(company__ticker="AAPL")
    assert sentiment.headline_count == 2
    assert sentiment.sentiment_score == pytest.approx(0.2)


@pytest.mark.django_db
@override_settings(NLP_ENGINE_URL="http://nlp.test")
def test_nlp_headlines_502_when_engine_down(client) -> None:
    Company.objects.create(ticker="AAPL")
    with respx.mock(base_url="http://nlp.test") as router:
        router.post("/score").mock(return_value=httpx.Response(500))
        resp = client.post(
            "/api/v1/nlp/headlines",
            data={"ticker": "AAPL", "headlines": ["whatever"]},
            content_type="application/json",
        )
    assert resp.status_code == 502
    assert CompanySentiment.objects.count() == 0


@pytest.mark.django_db
@override_settings(NLP_ENGINE_URL="http://nlp.test")
def test_nlp_headlines_rejects_mismatched_dates(client) -> None:
    Company.objects.create(ticker="AAPL")
    resp = client.post(
        "/api/v1/nlp/headlines",
        data={
            "ticker": "AAPL",
            "headlines": ["one", "two"],
            "published_at": ["2026-08-19T10:00:00Z"],
        },
        content_type="application/json",
    )
    assert resp.status_code == 422
