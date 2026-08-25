"""Tests del estrés de cartera (Fase 50: vista agregada de posiciones)."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from django.test import Client

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.portfolio.models import Position
from apps.portfolio.services import stress as mod
from apps.supply_chain.services.verdict_store import record_verdict


@pytest.fixture
def companies(db) -> dict[str, Company]:
    return {
        "MSFT": Company.objects.create(ticker="MSFT", cik="0000789019"),
        "KO": Company.objects.create(ticker="KO", cik="0000021344"),
    }


@pytest.fixture(autouse=True)
def no_scoring(monkeypatch):
    """Sin statements por defecto: scoring ausente = warning, no crash."""
    monkeypatch.setattr(mod, "scoring_snapshot", lambda company: None)
    monkeypatch.setattr(
        mod,
        "fair_value",
        lambda ticker: {"fair_price": None, "upside_pct": None, "warnings": []},
    )


def _price(company: Company, close: float) -> None:
    DailyPrice.objects.create(company=company, trade_date=date.today(), close=close)


def _position(company: Company, shares: float, avg_buy: float) -> None:
    Position.objects.create(
        company=company,
        average_buy_price=avg_buy,
        shares=shares,
        entry_date=date.today() - timedelta(days=30),
    )


def _result(ticker: str = "MSFT", verdict: str = "STRONG_BUY"):
    from apps.supply_chain.services.tribunal import TribunalResult

    return TribunalResult(
        ticker=ticker,
        quant="q",
        supply="s",
        geopolitical="g",
        devil="d",
        verdict=verdict,
        rationale=f"sentencia {verdict}",
        model="deepseek/deepseek-v4-flash",
    )


@pytest.mark.django_db
def test_happy_path_two_tickers_exact_math(companies: dict[str, Company]) -> None:
    _price(companies["MSFT"], 400.0)  # 100 sh → valor 40k, coste 30k
    _position(companies["MSFT"], 100, 300)
    _price(companies["KO"], 50.0)  # 200 sh → valor 10k, coste 10k
    _position(companies["KO"], 200, 50)

    out = mod.portfolio_stress()

    assert out["totals"] == {
        "tickers": 2,
        "lots": 2,
        "portfolio_value": 50_000.0,
        "cost_basis": 40_000.0,
        "unrealized_pl_abs": 10_000.0,
        "unrealized_pl_pct": 25.0,
    }
    msft, ko = out["positions"]
    assert msft["ticker"] == "MSFT"  # ordenado por peso desc
    assert msft["market_value"] == 40_000.0
    assert msft["unrealized_pl_pct"] == pytest.approx(33.33)
    assert msft["current_weight_pct"] == pytest.approx(80.0)
    assert msft["max_weight_pct"] is None  # sin veredicto → sin cap
    assert msft["headroom_pct"] is None
    assert any("sin veredicto" in w for w in out["warnings"])
    assert ko["current_weight_pct"] == pytest.approx(20.0)
    assert out["breaches"] == []


@pytest.mark.django_db
def test_dca_lots_aggregate_into_single_row(companies: dict[str, Company]) -> None:
    _price(companies["MSFT"], 130.0)
    _position(companies["MSFT"], 50, 100)
    _position(companies["MSFT"], 50, 140)

    out = mod.portfolio_stress()

    row = out["positions"][0]
    assert row["lots"] == 2
    assert row["shares"] == 100.0
    assert row["average_buy_price"] == 120.0
    assert row["cost_basis"] == 12_000.0
    assert row["market_value"] == 13_000.0
    assert row["unrealized_pl_pct"] == pytest.approx(8.33)
    assert out["totals"]["lots"] == 2
    assert out["totals"]["tickers"] == 1


@pytest.mark.django_db
def test_breach_when_weight_exceeds_cap(companies: dict[str, Company]) -> None:
    _price(companies["MSFT"], 400.0)
    _position(companies["MSFT"], 100, 350)
    record_verdict(_result(verdict="STRONG_BUY"), source="hunt")

    out = mod.portfolio_stress()

    # Única posición → peso 100% sobre cap STRONG_BUY 5%.
    assert out["positions"][0]["headroom_pct"] == pytest.approx(-95.0)
    assert out["breaches"] == [{"ticker": "MSFT", "weight_pct": 100.0, "cap_pct": 5.0}]


@pytest.mark.django_db
def test_altman_distress_halves_cap_and_flags_zone(
    companies: dict[str, Company], monkeypatch
) -> None:
    snapshot = SimpleNamespace(current={}, market_cap=400_000_000_000)
    monkeypatch.setattr(mod, "scoring_snapshot", lambda company: snapshot)
    monkeypatch.setattr(mod, "calculate_altman_z_score", lambda current, mcap: 1.0)
    monkeypatch.setattr(mod, "altman_zone", lambda z: "distress")
    _price(companies["MSFT"], 400.0)
    _position(companies["MSFT"], 100, 350)
    record_verdict(_result(verdict="STRONG_BUY"), source="hunt")

    out = mod.portfolio_stress()

    row = out["positions"][0]
    assert row["altman_z_score"] == 1.0
    assert row["altman_zone"] == "distress"
    assert row["max_weight_pct"] == 2.5  # cap 5% / 2
    assert out["distress_zones"] == ["MSFT"]
    assert any("distress" in w for w in row["warnings"])


@pytest.mark.django_db
def test_grey_zone_keeps_full_cap(companies: dict[str, Company], monkeypatch) -> None:
    snapshot = SimpleNamespace(current={}, market_cap=400_000_000_000)
    monkeypatch.setattr(mod, "scoring_snapshot", lambda company: snapshot)
    monkeypatch.setattr(mod, "calculate_altman_z_score", lambda current, mcap: 2.5)
    monkeypatch.setattr(mod, "altman_zone", lambda z: "grey")
    _price(companies["MSFT"], 400.0)
    _position(companies["MSFT"], 10, 350)
    record_verdict(_result(verdict="BUY"), source="hunt")

    out = mod.portfolio_stress()

    assert out["positions"][0]["max_weight_pct"] == 3.0
    assert out["distress_zones"] == []


@pytest.mark.django_db
def test_no_market_price_falls_back_to_avg_buy(companies: dict[str, Company]) -> None:
    _position(companies["MSFT"], 100, 300)

    out = mod.portfolio_stress()

    row = out["positions"][0]
    assert row["price_source"] == "avg_buy"
    assert row["price"] == 300.0
    assert row["unrealized_pl_pct"] == 0.0
    assert any("sin precio" in w for w in row["warnings"])
    assert any("MSFT: sin precio" in w for w in out["warnings"])


@pytest.mark.django_db
def test_fair_value_error_isolated_per_row(companies: dict[str, Company], monkeypatch) -> None:
    def boom(ticker: str):
        raise ValueError(f"empresa no ingerida: {ticker}")

    monkeypatch.setattr(mod, "fair_value", boom)
    _price(companies["MSFT"], 400.0)
    _position(companies["MSFT"], 100, 350)

    out = mod.portfolio_stress()

    row = out["positions"][0]
    assert row["upside_pct"] is None
    assert row["fair_value_price"] is None
    assert any("empresa no ingerida" in w for w in row["warnings"])
    assert out["totals"]["portfolio_value"] > 0  # la fila sobrevive al fallo


@pytest.mark.django_db
def test_cheap_holdings_flagged_by_upside_threshold(
    companies: dict[str, Company], monkeypatch
) -> None:
    monkeypatch.setattr(
        mod,
        "fair_value",
        lambda ticker: {"fair_price": 500.0, "upside_pct": 31.0, "warnings": []},
    )
    _price(companies["MSFT"], 400.0)
    _position(companies["MSFT"], 100, 350)

    out = mod.portfolio_stress()

    assert out["cheap_holdings"] == [{"ticker": "MSFT", "upside_pct": 31.0}]
    assert out["cheap_upside_threshold_pct"] == 25.0


@pytest.mark.django_db
def test_non_buy_verdict_has_no_cap(companies: dict[str, Company]) -> None:
    _price(companies["MSFT"], 400.0)
    _position(companies["MSFT"], 100, 350)
    record_verdict(_result(verdict="SELL"), source="monitor")

    out = mod.portfolio_stress()

    row = out["positions"][0]
    assert row["verdict"] == "SELL"
    assert row["max_weight_pct"] is None
    assert row["headroom_pct"] is None
    assert out["breaches"] == []
    assert out["non_buy_holdings"] == [{"ticker": "MSFT", "verdict": "SELL"}]
    assert any("posición activa con veredicto SELL" in w for w in row["warnings"])


@pytest.mark.django_db
def test_empty_portfolio_yields_zeroed_payload(db) -> None:
    out = mod.portfolio_stress()

    assert out["positions"] == []
    assert out["totals"]["tickers"] == 0
    assert out["totals"]["portfolio_value"] == 0.0
    assert out["totals"]["unrealized_pl_pct"] is None
    assert out["breaches"] == []
    assert out["distress_zones"] == []
    assert out["cheap_holdings"] == []


@pytest.mark.django_db
def test_zero_shares_lot_valued_at_zero(companies: dict[str, Company]) -> None:
    _position(companies["MSFT"], 0, 300)

    out = mod.portfolio_stress()

    row = out["positions"][0]
    assert row["shares"] == 0.0
    assert row["price"] == 0.0
    assert row["average_buy_price"] is None
    assert row["unrealized_pl_pct"] is None


@pytest.mark.django_db
def test_stress_endpoint(companies: dict[str, Company]) -> None:
    _price(companies["MSFT"], 400.0)
    _position(companies["MSFT"], 100, 350)

    response = Client().get("/api/v1/portfolio/stress")

    assert response.status_code == 200
    body = response.json()
    assert body["totals"]["tickers"] == 1
    assert body["positions"][0]["ticker"] == "MSFT"
    for key in ("breaches", "distress_zones", "cheap_holdings", "warnings"):
        assert key in body
