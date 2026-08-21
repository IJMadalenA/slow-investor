"""Tests de la app market: precios históricos y valuación."""

from __future__ import annotations

import time
from datetime import date

import pytest
from django.core.cache import cache
from django.test import override_settings

from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.market.models import DailyPrice
from apps.market.services import prices as prices_svc
from apps.market.services import valuation as valuation_svc

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="AAPL")


def _income(**overrides: float) -> dict[str, float]:
    data = {
        "weighted_ave_diluted_shares_os": 100.0,
        "diluted_eps": 10.0,
        "total_revenue": 10000.0,
        "net_income": 1000.0,
        "total_operating_income": 800.0,
        "cash_dividends_per_share": 2.0,
    }
    data.update(overrides)
    return data


def _balance(**overrides: float) -> dict[str, float]:
    data = {"total_equity": 5000.0, "total_liabilities": 3000.0, "cash_and_equivalents": 1000.0}
    data.update(overrides)
    return data


def _cash_flow(**overrides: float) -> dict[str, float]:
    data = {"depreciation_and_amortization": 200.0}
    data.update(overrides)
    return data


def _item(date_str: str = "2025-06-01", **overrides: float | None) -> dict[str, object]:
    item: dict[str, object] = {
        "date": date_str,
        "open": 195.0,
        "high": 205.0,
        "low": 190.0,
        "close": 200.0,
        "volume": 5.0,
    }
    item.update(overrides)
    return item


# --- valuación (funciones puras) ---


def test_compute_valuation_exact_numbers() -> None:
    result = valuation_svc.compute_valuation("aapl", 200.0, _income(), _balance(), _cash_flow())
    assert result["ticker"] == "AAPL"
    assert result["market_cap"] == 20000.0
    assert result["pe_ratio"] == 20.0
    assert result["pb_ratio"] == 4.0
    assert result["ps_ratio"] == 2.0
    assert result["enterprise_value"] == 22000.0
    assert result["ebitda"] == 1000.0
    assert result["ev_to_ebitda"] == 22.0
    assert result["dividend_yield"] == 0.01
    assert result["shares_outstanding"] == 100.0


def test_pe_ratio_nonpositive_eps_is_none() -> None:
    assert valuation_svc.pe_ratio(200.0, 0.0) is None
    assert valuation_svc.pe_ratio(200.0, -5.0) is None
    assert valuation_svc.pe_ratio(200.0, None) is None
    assert valuation_svc.pe_ratio(None, 10.0) is None


def test_ev_to_ebitda_nonpositive_is_none() -> None:
    assert valuation_svc.ev_to_ebitda(1000.0, 0.0) is None
    assert valuation_svc.ev_to_ebitda(1000.0, -100.0) is None


def test_compute_valuation_none_inputs() -> None:
    result = valuation_svc.compute_valuation("aapl", None, None, None, None)
    assert result["price"] is None
    assert result["market_cap"] is None
    assert result["pe_ratio"] is None
    assert result["ebitda"] is None


def test_compute_valuation_empty_statements() -> None:
    result = valuation_svc.compute_valuation("aapl", 200.0, {}, {}, {})
    assert result["shares_outstanding"] is None
    assert result["pe_ratio"] is None
    assert result["ps_ratio"] is None
    assert result["ebitda"] is None


# --- precios (servicio) ---


@override_settings(CACHES=LOCMEM)
def test_fetch_historical_caches_and_jsonifies() -> None:
    cache.clear()
    calls = {"n": 0}

    def fetcher() -> list[dict[str, object]]:
        calls["n"] += 1
        return [_item()]

    first = prices_svc.fetch_historical(
        "aapl", start_date="2025-01-01", end_date="2025-01-02", fetcher=fetcher
    )
    second = prices_svc.fetch_historical(
        "aapl", start_date="2025-01-01", end_date="2025-01-02", fetcher=fetcher
    )
    assert first == second
    assert first[0]["date"] == "2025-06-01"
    assert calls["n"] == 1


def test_parse_trade_date_edge_cases() -> None:
    assert prices_svc.parse_trade_date({"date": "2025-06-01"}) == date(2025, 6, 1)
    assert prices_svc.parse_trade_date({"date": date(2025, 6, 1)}) == date(2025, 6, 1)
    assert prices_svc.parse_trade_date({"date": None}) is None
    assert prices_svc.parse_trade_date({"date": "basura"}) is None
    assert prices_svc.parse_trade_date({}) is None


def test_ingest_prices_idempotent(company: Company) -> None:
    cache.clear()
    items = [_item("2025-06-01"), _item("2025-06-02")]
    created, updated = prices_svc.ingest_prices("aapl", fetcher=lambda: items)
    assert (created, updated) == (2, 0)
    created2, updated2 = prices_svc.ingest_prices("aapl", fetcher=lambda: items)
    assert (created2, updated2) == (0, 2)
    assert DailyPrice.objects.filter(company=company).count() == 2


def test_ingest_prices_skips_invalid_dates(company: Company) -> None:
    cache.clear()
    items = [_item("2025-06-01"), _item("nope")]
    created, _ = prices_svc.ingest_prices("aapl", fetcher=lambda: items)
    assert created == 1


def test_ingest_prices_rejects_corrupt_closes(company: Company) -> None:
    """F35.2: close ausente/cero/negativo no persiste (defensa en frontera)."""
    cache.clear()
    items = [
        _item("2025-06-01"),
        _item("2025-06-02", close=None),
        _item("2025-06-03", close=0),
        _item("2025-06-04", close=-5.0),
    ]
    created, _ = prices_svc.ingest_prices("aapl", fetcher=lambda: items)
    assert created == 1
    assert DailyPrice.objects.filter(company=company).count() == 1


def test_latest_price(company: Company) -> None:
    DailyPrice.objects.create(company=company, trade_date=date(2025, 6, 1), close=100.0)
    DailyPrice.objects.create(company=company, trade_date=date(2025, 6, 2), close=200.0)
    row = prices_svc.latest_price("aapl")
    assert row is not None
    assert row.close == 200.0


# --- API ---


def test_api_prices_list_ordered(client, company: Company) -> None:
    DailyPrice.objects.create(company=company, trade_date=date(2025, 6, 1), close=100.0)
    DailyPrice.objects.create(company=company, trade_date=date(2025, 6, 2), close=200.0)
    resp = client.get("/api/v1/companies/aapl/prices")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 2
    assert data[0]["trade_date"] == "2025-06-02"


def test_api_prices_filters(client, company: Company) -> None:
    DailyPrice.objects.create(company=company, trade_date=date(2025, 6, 1), close=100.0)
    DailyPrice.objects.create(company=company, trade_date=date(2025, 6, 10), close=110.0)
    resp = client.get("/api/v1/companies/aapl/prices?start=2025-06-05")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["trade_date"] == "2025-06-10"


def test_api_prices_404_without_rows(client, company: Company) -> None:
    resp = client.get("/api/v1/companies/aapl/prices")
    assert resp.status_code == 404


def test_api_prices_422_invalid_ticker(client) -> None:
    resp = client.get("/api/v1/companies/1234567890123456789/prices")
    assert resp.status_code == 422


def test_api_ingest_prices(client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        prices_svc,
        "ingest_prices",
        lambda ticker, start_date=None, end_date=None: (10, 2),
    )
    resp = client.post("/api/v1/companies/aapl/prices/ingest")
    assert resp.status_code == 200
    assert resp.json() == {"ticker": "AAPL", "fetched": 12, "created": 10, "updated": 2}


def test_api_valuation_full(client, company: Company) -> None:
    DailyPrice.objects.create(company=company, trade_date=date(2025, 6, 2), close=200.0)
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=date(2025, 3, 31),
        fiscal_period="FY",
        data=_income(),
    )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end=date(2025, 3, 31),
        fiscal_period="FY",
        data=_balance(),
    )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end=date(2025, 3, 31),
        fiscal_period="FY",
        data=_cash_flow(),
    )
    resp = client.get("/api/v1/companies/aapl/valuation")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ticker"] == "AAPL"
    assert data["pe_ratio"] == 20.0
    assert data["ev_to_ebitda"] == 22.0
    assert data["market_cap"] == 20000.0


def test_api_valuation_404_without_price(client, company: Company) -> None:
    resp = client.get("/api/v1/companies/aapl/valuation")
    assert resp.status_code == 404


# --- cadena de proveedores (F34.5: yfinance primario, FMP purgado) ---


def test_ensure_fmp_credentials_sets_secret() -> None:
    from openbb import obb

    from apps.market.services.prices import _ensure_fmp_credentials

    with override_settings(FMP_API_KEY="test-fmp-key"):
        obb.user.credentials.fmp_api_key = None  # ty: ignore[unresolved-attribute]
        _ensure_fmp_credentials()
        creds = obb.user.credentials  # ty: ignore[unresolved-attribute]
        assert creds.fmp_api_key is not None
        assert creds.fmp_api_key.get_secret_value() == "test-fmp-key"
        obb.user.credentials.fmp_api_key = None  # ty: ignore[unresolved-attribute]


def test_ensure_fmp_credentials_without_key_is_noop() -> None:
    from openbb import obb

    from apps.market.services.prices import _ensure_fmp_credentials

    with override_settings(FMP_API_KEY=""):
        obb.user.credentials.fmp_api_key = None  # ty: ignore[unresolved-attribute]
        assert _ensure_fmp_credentials() is False
        assert obb.user.credentials.fmp_api_key is None  # ty: ignore[unresolved-attribute]


def test_ensure_tiingo_credentials_sets_secret() -> None:
    from openbb import obb

    from apps.market.services.prices import _ensure_tiingo_credentials

    with override_settings(TIINGO_TOKEN="test-tiingo-token"):
        obb.user.credentials.tiingo_token = None  # ty: ignore[unresolved-attribute]
        assert _ensure_tiingo_credentials() is True
        creds = obb.user.credentials  # ty: ignore[unresolved-attribute]
        assert creds.tiingo_token is not None
        assert creds.tiingo_token.get_secret_value() == "test-tiingo-token"
        obb.user.credentials.tiingo_token = None  # ty: ignore[unresolved-attribute]


def test_ensure_tiingo_credentials_without_token_is_noop() -> None:
    from openbb import obb

    from apps.market.services.prices import _ensure_tiingo_credentials

    with override_settings(TIINGO_TOKEN=""):
        obb.user.credentials.tiingo_token = None  # ty: ignore[unresolved-attribute]
        assert _ensure_tiingo_credentials() is False
        assert obb.user.credentials.tiingo_token is None  # ty: ignore[unresolved-attribute]


def test_ensure_av_credentials_sets_secret() -> None:
    from openbb import obb

    from apps.market.services.prices import _ensure_av_credentials

    with override_settings(ALPHA_VANTAGE_API_KEY="test-av-key"):
        obb.user.credentials.alpha_vantage_api_key = None  # ty: ignore[unresolved-attribute]
        assert _ensure_av_credentials() is True
        creds = obb.user.credentials  # ty: ignore[unresolved-attribute]
        assert creds.alpha_vantage_api_key is not None
        assert creds.alpha_vantage_api_key.get_secret_value() == "test-av-key"
        obb.user.credentials.alpha_vantage_api_key = None  # ty: ignore[unresolved-attribute]


def test_ensure_av_credentials_without_key_is_noop() -> None:
    from openbb import obb

    from apps.market.services.prices import _ensure_av_credentials

    with override_settings(ALPHA_VANTAGE_API_KEY=""):
        obb.user.credentials.alpha_vantage_api_key = None  # ty: ignore[unresolved-attribute]
        assert _ensure_av_credentials() is False
        assert obb.user.credentials.alpha_vantage_api_key is None  # ty: ignore[unresolved-attribute]


def test_obb_fetch_falls_back_to_cboe_on_yfinance_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbb import obb
    from openbb_core.provider.utils.errors import EmptyDataError

    calls: list[dict[str, object]] = []

    def fake_historical(symbol: str, start_date: object, end_date: object, provider: str) -> object:
        calls.append({"symbol": symbol, "provider": provider})
        if provider == "yfinance":
            raise EmptyDataError("Yahoo bloqueado")
        return type("R", (), {"results": [_item()]})()

    fake_router = type("R", (), {"historical": staticmethod(fake_historical)})()
    monkeypatch.setattr(type(obb.equity), "price", fake_router)  # ty: ignore[unresolved-attribute]
    monkeypatch.setattr(time, "sleep", lambda s: None)
    with override_settings(CACHES=LOCMEM, TIINGO_TOKEN="", ALPHA_VANTAGE_API_KEY=""):
        monkeypatch.setattr(prices_svc, "_ensure_tiingo_credentials", lambda: False)
        monkeypatch.setattr(prices_svc, "_ensure_av_credentials", lambda: False)
        cache.clear()
        result = prices_svc._obb_fetch("FN", "2025-01-01", "2025-06-01")
    assert [c["provider"] for c in calls] == ["yfinance", "cboe"]
    assert result[0]["close"] == 200.0


def test_obb_fetch_uses_tiingo_when_yfinance_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from openbb import obb
    from openbb_core.provider.utils.errors import EmptyDataError

    calls: list[str] = []

    def fake_historical(symbol: str, start_date: object, end_date: object, provider: str) -> object:
        calls.append(provider)
        if provider == "yfinance":
            raise EmptyDataError("Yahoo bloqueado")
        return type("R", (), {"results": [_item()]})()

    fake_router = type("R", (), {"historical": staticmethod(fake_historical)})()
    monkeypatch.setattr(type(obb.equity), "price", fake_router)  # ty: ignore[unresolved-attribute]
    monkeypatch.setattr(time, "sleep", lambda s: None)
    with override_settings(CACHES=LOCMEM, TIINGO_TOKEN="test-token", ALPHA_VANTAGE_API_KEY=""):
        monkeypatch.setattr(prices_svc, "_ensure_tiingo_credentials", lambda: True)
        monkeypatch.setattr(prices_svc, "_ensure_av_credentials", lambda: False)
        cache.clear()
        result = prices_svc._obb_fetch("FN", "2025-01-01", "2025-06-01")
    assert calls == ["yfinance", "tiingo"]
    assert result[0]["close"] == 200.0


def test_obb_fetch_uses_alpha_vantage_when_yfinance_and_tiingo_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbb import obb
    from openbb_core.provider.utils.errors import EmptyDataError

    calls: list[str] = []

    def fake_historical(symbol: str, start_date: object, end_date: object, provider: str) -> object:
        calls.append(provider)
        if provider in ("yfinance", "tiingo"):
            raise EmptyDataError("bloqueado")
        return type("R", (), {"results": [_item()]})()

    fake_router = type("R", (), {"historical": staticmethod(fake_historical)})()
    monkeypatch.setattr(type(obb.equity), "price", fake_router)  # ty: ignore[unresolved-attribute]
    monkeypatch.setattr(time, "sleep", lambda s: None)
    with override_settings(
        CACHES=LOCMEM,
        TIINGO_TOKEN="test-token",
        ALPHA_VANTAGE_API_KEY="test-av-key",
    ):
        monkeypatch.setattr(prices_svc, "_ensure_tiingo_credentials", lambda: True)
        monkeypatch.setattr(prices_svc, "_ensure_av_credentials", lambda: True)
        cache.clear()
        result = prices_svc._obb_fetch("FN", "2025-01-01", "2025-06-01")
    assert calls == ["yfinance", "tiingo", "alpha_vantage"]
    assert result[0]["close"] == 200.0


def test_api_valuation_ignores_quarterly_when_fy_exists(client, company: Company) -> None:
    DailyPrice.objects.create(company=company, trade_date=date(2025, 6, 2), close=200.0)
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=date(2025, 3, 31),
        fiscal_period="FY",
        data=_income(),
    )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end=date(2025, 3, 31),
        fiscal_period="FY",
        data=_balance(),
    )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end=date(2025, 3, 31),
        fiscal_period="FY",
        data=_cash_flow(),
    )
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=date(2025, 6, 30),
        fiscal_period="Q2",
        data=_income(total_revenue=50.0, net_income=5.0),
    )
    resp = client.get("/api/v1/companies/aapl/valuation")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_revenue"] == 10000.0
    assert data["pe_ratio"] == 20.0


@pytest.mark.django_db
def test_api_ingest_prices_upstream_error_502(client, monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.core.services.client import UpstreamError
    from apps.market import api as market_api

    def boom(ticker: str, start_date=None, end_date=None) -> None:
        raise UpstreamError("FMP timeout")

    monkeypatch.setattr(market_api.prices_svc, "ingest_prices", boom)
    resp = client.post("/api/v1/companies/aapl/prices/ingest")
    assert resp.status_code == 502
    assert "upstream de precios" in resp.json()["detail"]


def test_obb_fetch_yfinance_has_no_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    from openbb import obb

    sleeps: list[float] = []

    def fake_historical(symbol: str, start_date: object, end_date: object, provider: str) -> object:
        return type("R", (), {"results": [_item()]})()

    fake_router = type("R", (), {"historical": staticmethod(fake_historical)})()
    monkeypatch.setattr(type(obb.equity), "price", fake_router)  # ty: ignore[unresolved-attribute]
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    with override_settings(CACHES=LOCMEM, TIINGO_TOKEN="", ALPHA_VANTAGE_API_KEY=""):
        monkeypatch.setattr(prices_svc, "_ensure_tiingo_credentials", lambda: False)
        monkeypatch.setattr(prices_svc, "_ensure_av_credentials", lambda: False)
        cache.clear()
        prices_svc._obb_fetch("AAPL", "2025-01-01", "2025-06-01")
    assert sleeps == []


def test_obb_fetch_delays_each_provider_link(monkeypatch: pytest.MonkeyPatch) -> None:
    from openbb import obb
    from openbb_core.provider.utils.errors import EmptyDataError

    from apps.core.services.client import RATE_LIMIT_DELAYS

    sleeps: list[float] = []

    def fake_historical(symbol: str, start_date: object, end_date: object, provider: str) -> object:
        if provider == "yfinance":
            raise EmptyDataError("Yahoo bloqueado")
        return type("R", (), {"results": [_item()]})()

    fake_router = type("R", (), {"historical": staticmethod(fake_historical)})()
    monkeypatch.setattr(type(obb.equity), "price", fake_router)  # ty: ignore[unresolved-attribute]
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    with override_settings(CACHES=LOCMEM, TIINGO_TOKEN="test-token", ALPHA_VANTAGE_API_KEY=""):
        monkeypatch.setattr(prices_svc, "_ensure_tiingo_credentials", lambda: True)
        monkeypatch.setattr(prices_svc, "_ensure_av_credentials", lambda: False)
        cache.clear()
        prices_svc._obb_fetch("FN", "2025-01-01", "2025-06-01")
    assert sleeps == [RATE_LIMIT_DELAYS["tiingo"]]
