"""Tests del backfill de sentimiento (F55.4)."""

from __future__ import annotations

import pytest
from django.core.management import call_command

from apps.core.services.margin_watch import WATCHLIST_PATH
from apps.filings.models import Company
from apps.nlp.models import CompanySentiment

NEWS = [
    {"title": "Empresa bate récords", "snippet": "s", "url": "u"},
    {"title": "Expansión internacional", "snippet": "s", "url": "u"},
]


@pytest.fixture
def universe(db) -> list[Company]:
    a = Company.objects.create(ticker="AAAA", cik="a", name="Alpha Corp")
    Company.objects.create(ticker="BBBB", cik="b", name="Beta Inc")
    return [a]


def _run(monkeypatch, *, news_by_ticker, score=0.42, limit=10, force=False, engine_fail=False):
    """Patch de news + motor; devuelve los tickers puntuados."""

    def fake_news(ticker, name, *, fetcher=None):
        return news_by_ticker.get(ticker, [])

    scores: list[str] = []

    def fake_score(headlines, *, published_at=None):
        if engine_fail:
            raise RuntimeError("nlp_engine caído")
        scores.append(headlines[0])
        return score

    monkeypatch.setattr(
        "apps.nlp.management.commands.sentiment_backfill.get_company_news", fake_news
    )
    monkeypatch.setattr(
        "apps.nlp.management.commands.sentiment_backfill.compute_sentiment", fake_score
    )

    original = WATCHLIST_PATH.read_text(encoding="utf-8")
    WATCHLIST_PATH.write_text('{"tickers": ["AAAA", "BBBB"]}', encoding="utf-8")
    try:
        call_command(
            "sentiment_backfill",
            limit=limit,
            sleep=0,
            force=force,
            stdout=type("O", (), {"write": staticmethod(lambda *_: None)})(),
        )
    finally:
        WATCHLIST_PATH.write_text(original, encoding="utf-8")
    return scores


@pytest.mark.django_db
def test_backfill_scores_missing_companies_only(universe, monkeypatch) -> None:
    """Pilota AAAA; BBBB ya tiene fila → checkpoint lo salta."""
    CompanySentiment.objects.create(company=universe[0], sentiment_score=0.1)

    scored = _run(
        monkeypatch,
        news_by_ticker={"AAAA": NEWS, "BBBB": NEWS},
    )

    assert scored == ["Empresa bate récords"]  # solo BBBB (AAAA saltada)
    row = CompanySentiment.objects.get(company__ticker="BBBB")
    assert row.sentiment_score == pytest.approx(0.42)
    assert "bate récords" in row.source_data


@pytest.mark.django_db
def test_backfill_force_redispatches(universe, monkeypatch) -> None:
    CompanySentiment.objects.create(company=universe[0], sentiment_score=0.1)

    scored = _run(monkeypatch, news_by_ticker={"AAAA": NEWS, "BBBB": NEWS}, force=True)

    assert len(scored) == 2
    assert CompanySentiment.objects.count() == 2


@pytest.mark.django_db
def test_backfill_respects_limit(universe, monkeypatch) -> None:
    scored = _run(monkeypatch, news_by_ticker={"AAAA": NEWS, "BBBB": NEWS}, limit=1)

    assert len(scored) == 1


@pytest.mark.django_db
def test_backfill_skips_companies_without_news(universe, monkeypatch) -> None:
    """Sin titulares no se guarda fila (la próxima corrida reintenta)."""
    scored = _run(monkeypatch, news_by_ticker={"AAAA": [], "BBBB": []})

    assert scored == []
    assert CompanySentiment.objects.count() == 0


@pytest.mark.django_db
def test_backfill_survives_engine_failure(universe, monkeypatch) -> None:
    """Motor caído: sigue con el resto, no explota el comando."""
    scored = _run(monkeypatch, news_by_ticker={"AAAA": NEWS, "BBBB": NEWS}, engine_fail=True)

    assert scored == []
    assert CompanySentiment.objects.count() == 0
