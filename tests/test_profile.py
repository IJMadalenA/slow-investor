"""Tests del enriquecimiento de metadatos (cascada FMP -> SEC)."""

import sys
from types import SimpleNamespace

import pytest
from django.test import override_settings

from apps.core.services.client import RATE_LIMIT_DELAYS
from apps.filings.models import Company
from apps.filings.services import profile as svc
from apps.filings.services.ingestion import ingest_company


class FakeProfileResult:
    def __init__(self, results: list[dict]):
        self.results = results


def _fake_fmp_equity(rows: list[dict] | None, *, fail: bool = False):
    class FakeEquity:
        def profile(self, symbol, provider):
            if fail:
                raise RuntimeError("boom")
            return FakeProfileResult(rows or [])

    credentials = SimpleNamespace(fmp_api_key=None, tiingo_token=None, alpha_vantage_api_key=None)
    return SimpleNamespace(
        obb=SimpleNamespace(equity=FakeEquity(), user=SimpleNamespace(credentials=credentials))
    )


@pytest.fixture
def aapl(db) -> Company:
    return Company.objects.create(ticker="AAPL")


@pytest.mark.django_db
@override_settings(FMP_API_KEY="test-fmp-key")
def test_fetch_fmp_profile_maps_fields(monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "openbb",
        _fake_fmp_equity(
            [{"name": "Apple Inc.", "cik": "320193", "stock_exchange": "NASDAQ", "sic": "3571"}]
        ),
    )
    result = svc._fetch_fmp_profile("AAPL")
    assert result == {
        "name": "Apple Inc.",
        "cik": "320193",
        "exchange": "NASDAQ",
        "sic": "3571",
        "sector": "",
        "market_cap": "",
    }


@pytest.mark.django_db
def test_fetch_fmp_profile_none_on_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "openbb", _fake_fmp_equity(None, fail=True))
    assert svc._fetch_fmp_profile("AAPL") is None


@pytest.mark.django_db
def test_fetch_fmp_profile_none_on_empty(monkeypatch):
    monkeypatch.setitem(sys.modules, "openbb", _fake_fmp_equity([]))
    assert svc._fetch_fmp_profile("AAPL") is None


@pytest.mark.django_db
@override_settings(FMP_API_KEY="")
def test_fetch_fmp_profile_skips_without_key(monkeypatch, caplog):
    monkeypatch.setitem(
        sys.modules,
        "openbb",
        _fake_fmp_equity([{"name": "Apple Inc.", "cik": "320193"}]),
    )
    with caplog.at_level("WARNING"):
        result = svc._fetch_fmp_profile("AAPL")
    assert result is None
    assert "FMP_API_KEY sin configurar" in caplog.text


@pytest.mark.django_db
def test_cascade_prefers_fmp(monkeypatch):
    monkeypatch.setattr(
        svc,
        "_fetch_fmp_profile",
        lambda symbol: {"name": "Apple Inc.", "cik": "320193", "exchange": "NASDAQ", "sic": "3571"},
    )
    monkeypatch.setattr(
        svc,
        "_fetch_sec_tickers_map",
        lambda: {"AAPL": {"name": "SEC Apple", "cik": "320193"}},
    )
    profile = svc.fetch_company_profile("AAPL")
    assert profile["name"] == "Apple Inc."
    assert profile["exchange"] == "NASDAQ"


@pytest.mark.django_db
def test_cascade_falls_back_to_sec(monkeypatch):
    monkeypatch.setattr(svc, "_fetch_fmp_profile", lambda symbol: None)
    monkeypatch.setattr(
        svc, "_fetch_sec_tickers_map", lambda: {"AAPL": {"name": "SEC Apple", "cik": "320193"}}
    )
    profile = svc.fetch_company_profile("AAPL")
    assert profile == {
        "name": "SEC Apple",
        "cik": "320193",
        "exchange": "",
        "sic": "",
        "sector": "",
    }


@pytest.mark.django_db
def test_cascade_total_failure_returns_empty(monkeypatch):
    monkeypatch.setattr(svc, "_fetch_fmp_profile", lambda symbol: None)
    monkeypatch.setattr(svc, "_fetch_sec_tickers_map", dict)
    assert svc.fetch_company_profile("AAPL") == {
        "name": "",
        "cik": "",
        "exchange": "",
        "sic": "",
        "sector": "",
    }


@pytest.mark.django_db
def test_enrich_only_fills_empty_fields(monkeypatch, aapl):
    aapl.name = "Ya Nombre"
    aapl.save(update_fields=["name"])
    monkeypatch.setattr(
        svc,
        "fetch_company_profile",
        lambda ticker: {
            "name": "Otro Nombre",
            "cik": "320193",
            "exchange": "NASDAQ",
            "sic": "3571",
        },
    )
    assert svc.enrich_company(aapl) is True
    aapl.refresh_from_db()
    assert aapl.name == "Ya Nombre"  # NO sobrescribe
    assert aapl.cik == "320193"
    assert aapl.exchange == "NASDAQ"


@pytest.mark.django_db
def test_enrich_no_crash_on_failure(monkeypatch, aapl):
    def boom(ticker):
        raise RuntimeError("red caída")

    monkeypatch.setattr(svc, "fetch_company_profile", boom)
    assert svc.enrich_company(aapl) is False


@pytest.mark.django_db
def test_ingest_company_enriches(monkeypatch, aapl):
    called: dict[str, str] = {}

    def fake_enrich(company):
        company.name = "Enriquecido"
        company.save(update_fields=["name"])
        called["ticker"] = company.ticker

    monkeypatch.setattr(svc, "enrich_company", fake_enrich)
    monkeypatch.setattr(
        "apps.filings.services.ingestion.get_company_filings", lambda symbol, fetcher=None: []
    )
    result = ingest_company("AAPL")
    assert called == {"ticker": "AAPL"}
    assert result.company.name == "Enriquecido"


@pytest.mark.django_db
@override_settings(FMP_API_KEY="test-fmp-key")
def test_fetch_fmp_profile_sleeps_before_request(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setitem(
        sys.modules,
        "openbb",
        _fake_fmp_equity([{"name": "Apple Inc.", "cik": "320193", "stock_exchange": "NASDAQ"}]),
    )
    monkeypatch.setattr(svc.time, "sleep", lambda s: sleeps.append(s))
    result = svc._fetch_fmp_profile("AAPL")
    assert result is not None
    assert sleeps == [RATE_LIMIT_DELAYS["fmp"]]


# --- backfill SIC vía EDGAR submissions (Fase 59) ----------------------------


@pytest.mark.django_db
def test_fetch_sic_from_edgar_happy_path(monkeypatch):
    monkeypatch.setattr(
        svc, "fetch_cached", lambda key, fetcher, ttl: {"sic": "3571", "sicDescription": "x"}
    )
    assert svc.fetch_sic_from_edgar("0000320193") == "3571"


@pytest.mark.django_db
def test_fetch_sic_from_edgar_empty_cik_returns_empty():
    assert svc.fetch_sic_from_edgar(None) == ""
    assert svc.fetch_sic_from_edgar("") == ""


@pytest.mark.django_db
def test_fetch_sic_from_edgar_invalid_cik_returns_empty():
    assert svc.fetch_sic_from_edgar("no-es-un-cik") == ""


@pytest.mark.django_db
def test_fetch_sic_from_edgar_upstream_failure_returns_empty(monkeypatch):
    def boom(key, fetcher, ttl):
        raise RuntimeError("sec down")

    monkeypatch.setattr(svc, "fetch_cached", boom)
    assert svc.fetch_sic_from_edgar("1234") == ""


@pytest.mark.django_db
def test_fetch_sic_from_edgar_missing_sic_key_returns_empty(monkeypatch):
    monkeypatch.setattr(svc, "fetch_cached", lambda key, fetcher, ttl: {"entityType": "operating"})
    assert svc.fetch_sic_from_edgar("1234") == ""
