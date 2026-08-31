"""Tests del Radar Semántico V2 (opción B: el ciclo completo vive en Django).

POST /nlp/radar-scan: universo activo → RSS Yahoo por ticker → filtro 48h →
FinBERT → persistencia en CompanySentiment. n8n solo dispara el POST.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from django.test import Client

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.nlp.models import CompanySentiment
from apps.nlp.services import radar as radar_svc

# --- fixtures ----------------------------------------------------------------


YAHOO_RSS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <title>Yahoo Finance</title>
  <item>
    <title>Apple reporta récord trimestral</title>
    <link>https://finance.yahoo.com/news/a1</link>
    <pubDate>{fresh}</pubDate>
  </item>
  <item>
    <title>Rumor de compra en el sector de semiconductores</title>
    <link>https://finance.yahoo.com/news/a2</link>
    <pubDate>{stale}</pubDate>
  </item>
  <item>
    <title>Sin fecha de publicación parseable</title>
    <link>https://finance.yahoo.com/news/a3</link>
    <pubDate>fecha-invalida</pubDate>
  </item>
</channel></rss>
"""


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="AAPL", cik="0000320193", sic="3571")


@pytest.fixture
def fresh(stamp_factory) -> datetime:
    return stamp_factory


@pytest.fixture
def stamp_factory():
    """Datetime 'ahora' reloj-fijo para los tests del filtro 48h."""

    def _now() -> datetime:
        return datetime.now(UTC)

    return _now


def _rss_body(fresh: datetime, stale: datetime) -> str:
    return YAHOO_RSS_XML.format(
        fresh=fresh.strftime("%a, %d %b %Y %H:%M:%S %z"),
        stale=stale.strftime("%a, %d %b %Y %H:%M:%S %z"),
    )


def _patch_fetch(monkeypatch, body: str) -> None:
    monkeypatch.setattr(radar_svc, "_fetch_rss_body", lambda ticker: body, raising=True)


def _patch_sentiment(monkeypatch) -> None:
    monkeypatch.setattr(
        radar_svc,
        "compute_sentiment",
        lambda headlines, published_at=None: 0.42,
        raising=True,
    )


# --- parser RSS ----------------------------------------------------------------


def test_parse_rss_extracts_titles_and_dates(company, monkeypatch) -> None:
    """El parser es extracción PURA: titulares con fecha parseable; sin fecha
    → descartado (sin fecha no hay decaimiento EMA — doctrina FinBERT). El
    filtro 48h es etapa aparte (_fresh_window_headlines)."""
    fresh = datetime.now(UTC)
    stale = fresh - timedelta(days=7)
    _patch_fetch(monkeypatch, _rss_body(fresh, stale))

    headlines, dates = radar_svc.fetch_yahoo_headlines("AAPL")

    assert headlines == [
        "Apple reporta récord trimestral",
        "Rumor de compra en el sector de semiconductores",
    ]
    assert len(dates) == 2
    assert dates[0].date() == fresh.date()
    assert dates[1].date() == stale.date()


def test_fresh_window_filters_stale(company) -> None:
    """El filtro 48h: solo titulares dentro de la ventana doctrinal."""
    fresh = datetime.now(UTC)
    stale = fresh - timedelta(days=3)
    headlines, dates = radar_svc._fresh_window_headlines(["nuevo", "viejo"], [fresh, stale])
    assert headlines == ["nuevo"]
    assert dates == [fresh]


def test_parse_rss_garbage_xml_raises_domain_error(monkeypatch) -> None:
    monkeypatch.setattr(radar_svc, "_fetch_rss_body", lambda ticker: "<rss><chan", raising=True)
    with pytest.raises(radar_svc.RadarFetchError):
        radar_svc.fetch_yahoo_headlines("AAPL")


def test_fetch_http_failure_raises_domain_error(monkeypatch) -> None:
    def boom(ticker: str) -> str:
        raise radar_svc.RadarFetchError("yahoo 503")

    monkeypatch.setattr(radar_svc, "_fetch_rss_body", boom, raising=True)
    with pytest.raises(radar_svc.RadarFetchError):
        radar_svc.fetch_yahoo_headlines("AAPL")


# --- scan_universe ---------------------------------------------------------------


@pytest.mark.django_db
def test_scan_universe_happy_path(company, monkeypatch) -> None:
    fresh = datetime.now(UTC)
    stale = fresh - timedelta(days=7)
    _patch_fetch(monkeypatch, _rss_body(fresh, stale))
    _patch_sentiment(monkeypatch)
    monkeypatch.setattr(radar_svc, "active_universe", lambda: {"tickers": ["AAPL"]})

    stats = radar_svc.scan_universe()

    assert stats["analyzed"] == 1
    assert stats["skipped_no_headlines"] == 0
    assert stats["failed"] == 0
    sentiment = CompanySentiment.objects.get(company=company)
    assert sentiment.headline_count == 1
    assert sentiment.source_data["headlines"] == ["Apple reporta récord trimestral"]
    assert SystemEvent.objects.filter(kind=SystemEvent.Kind.SCORE).count() == 1


@pytest.mark.django_db
def test_stale_headlines_are_skipped(company, monkeypatch) -> None:
    stale = datetime.now(UTC) - timedelta(days=3)
    _patch_fetch(monkeypatch, _rss_body(stale, stale - timedelta(days=1)))
    _patch_sentiment(monkeypatch)
    monkeypatch.setattr(radar_svc, "active_universe", lambda: {"tickers": ["AAPL"]})

    stats = radar_svc.scan_universe()

    assert stats["analyzed"] == 0
    assert stats["skipped_no_headlines"] == 1
    assert not CompanySentiment.objects.exists()


@pytest.mark.django_db
def test_fetch_failure_counts_failed_and_continues(company, monkeypatch) -> None:
    company2 = Company.objects.create(ticker="MSFT", cik="0000789019", sic="3571")
    calls: list[str] = []

    def flaky_fetch(ticker: str) -> str:
        calls.append(ticker)
        if ticker == "AAPL":
            raise radar_svc.RadarFetchError("yahoo 503")
        return _rss_body(datetime.now(UTC), datetime.now(UTC))

    monkeypatch.setattr(radar_svc, "_fetch_rss_body", flaky_fetch, raising=True)
    _patch_sentiment(monkeypatch)
    monkeypatch.setattr(radar_svc, "active_universe", lambda: {"tickers": ["AAPL", "MSFT"]})

    stats = radar_svc.scan_universe()

    assert stats["failed"] == 1
    assert stats["failed_tickers"] == ["AAPL"]
    assert stats["analyzed"] == 1
    assert CompanySentiment.objects.filter(company=company2).exists()


@pytest.mark.django_db
def test_universe_cap(monkeypatch) -> None:
    tickers = [f"T{i:03d}" for i in range(210)]
    monkeypatch.setattr(radar_svc, "active_universe", lambda: {"tickers": tickers})
    monkeypatch.setattr(
        radar_svc, "_fetch_rss_body", lambda t: "<rss><channel></channel></rss>", raising=True
    )

    stats = radar_svc.scan_universe()

    assert stats["universe_total"] == 210
    assert stats["capped_to"] == radar_svc.RADAR_MAX_TICKERS


@pytest.mark.django_db
def test_scan_runs_under_single_flight(monkeypatch) -> None:
    """La corrida completa vive bajo su clave de single-flight (patrón F-1)."""
    used: list[int] = []
    real = radar_svc.single_flight

    def spy(key: int):  # type: ignore[no-untyped-def]
        used.append(key)
        return real(key)

    monkeypatch.setattr(radar_svc, "active_universe", lambda: {"tickers": []})
    monkeypatch.setattr(radar_svc, "single_flight", spy)
    radar_svc.scan_universe()
    assert used == [radar_svc.SINGLE_FLIGHT_RADAR]


@pytest.mark.django_db
def test_empty_universe_clean_stats(monkeypatch) -> None:
    monkeypatch.setattr(radar_svc, "active_universe", lambda: {"tickers": []})
    stats = radar_svc.scan_universe()
    assert stats["analyzed"] == 0
    assert stats["universe_total"] == 0


# --- endpoint ---------------------------------------------------------------------


@pytest.mark.django_db
def test_radar_scan_endpoint_returns_stats(client: Client, monkeypatch) -> None:

    monkeypatch.setattr(radar_svc, "active_universe", lambda: {"tickers": []})
    response = client.post("/api/v1/nlp/radar-scan")
    assert response.status_code == 200
    body = response.json()
    assert body["universe_total"] == 0
    assert body["analyzed"] == 0


@pytest.mark.django_db
def test_radar_scan_endpoint_500_on_crash(client: Client, monkeypatch) -> None:
    """Contrato orquestado: fallo interno → 500 limpio, jamás 200 con error."""

    def boom(*args: object, **kwargs: object) -> dict:
        raise RuntimeError("catástrofe del radar")

    monkeypatch.setattr(radar_svc, "scan_universe", boom)
    response = client.post("/api/v1/nlp/radar-scan")
    assert response.status_code == 500
