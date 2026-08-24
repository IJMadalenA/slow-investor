"""Tests de la propuesta de posición (Fase 40: sizing determinista)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.portfolio.models import Position
from apps.portfolio.services import proposal as mod
from apps.supply_chain.services.verdict_store import record_verdict


def _result(ticker: str = "MSFT", verdict: str = "BUY"):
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


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="MSFT", cik="0000789019")


@pytest.fixture(autouse=True)
def no_scoring(monkeypatch):
    """Sin statements en la mayoría de tests: scoring ausente = warning, no crash."""
    monkeypatch.setattr(mod, "scoring_snapshot", lambda company: None)


@pytest.mark.django_db
def test_proposal_without_verdict_raises(company: Company) -> None:
    with pytest.raises(ValueError, match="sin veredictos"):
        mod.position_proposal("MSFT")


@pytest.mark.django_db
def test_open_new_buy_gets_level_cap(company: Company) -> None:
    record_verdict(_result(verdict="BUY"), source="hunt")
    out = mod.position_proposal("MSFT")
    assert out["action"] == "OPEN_NEW"
    assert out["max_weight_pct"] == 3.0
    assert out["suggested_weight_pct"] == 3.0
    assert out["current_weight_pct"] == 0.0


@pytest.mark.django_db
def test_sell_verdict_means_none(company: Company) -> None:
    record_verdict(_result(verdict="SELL"), source="monitor")
    out = mod.position_proposal("MSFT")
    assert out["action"] == "NONE"
    assert out["suggested_weight_pct"] == 0.0


@pytest.mark.django_db
def test_add_dca_when_position_exists_under_cap(company: Company) -> None:
    record_verdict(_result(verdict="STRONG_BUY"), source="hunt")
    DailyPrice.objects.create(company=company, trade_date=date.today(), close=400.0)
    # 100 acciones x $400 = $40k sobre cartera de $1M → 4% actual, cap 5%.
    Position.objects.create(
        company=company,
        average_buy_price=350,
        shares=100,
        entry_date=date.today() - timedelta(days=30),
    )
    other = Company.objects.create(ticker="AAPL")
    Position.objects.create(
        company=other,
        average_buy_price=9600,
        shares=100,
        entry_date=date.today(),
    )  # $960k → cartera total $1M
    out = mod.position_proposal("MSFT")
    assert out["action"] == "ADD_DCA"
    assert out["current_weight_pct"] == pytest.approx(4.0)
    assert out["headroom_pct"] == pytest.approx(1.0)
    assert out["suggested_weight_pct"] == pytest.approx(min(1.0, 5.0 * mod.ADD_FRACTION))


@pytest.mark.django_db
def test_hold_observe_when_cap_reached(company: Company) -> None:
    record_verdict(_result(verdict="BUY"), source="hunt")
    DailyPrice.objects.create(company=company, trade_date=date.today(), close=300.0)
    Position.objects.create(
        company=company, average_buy_price=280, shares=100, entry_date=date.today()
    )
    out = mod.position_proposal("MSFT")
    # Sin otras posiciones, peso relativo = 100% ≥ cap 3% → observar.
    assert out["action"] == "HOLD_OBSERVE"


@pytest.mark.django_db
def test_altman_distress_halves_cap(company: Company, monkeypatch) -> None:
    from types import SimpleNamespace

    snapshot = SimpleNamespace(current={}, market_cap=400_000_000_000)
    monkeypatch.setattr(mod, "scoring_snapshot", lambda company: snapshot)
    monkeypatch.setattr(mod, "calculate_altman_z_score", lambda current, mcap: 1.0)
    monkeypatch.setattr(mod, "altman_zone", lambda z: "distress")
    record_verdict(_result(verdict="STRONG_BUY"), source="hunt")
    out = mod.position_proposal("MSFT")
    assert out["max_weight_pct"] == 2.5
    assert any("distress" in w for w in out["warnings"])


@pytest.mark.django_db
def test_hit_rate_attached_from_empty_scorecard(company: Company) -> None:
    record_verdict(_result(verdict="SPECULATIVE_BUY"), source="mcp")
    out = mod.position_proposal("MSFT")
    assert out["hit_rate_level"] is None
    assert out["level_samples"] == 0


@pytest.mark.django_db
def test_fair_value_fields_flow_into_proposal(company: Company, monkeypatch) -> None:
    record_verdict(_result(verdict="BUY"), source="hunt")
    monkeypatch.setattr(
        mod.fair_value,
        "fair_value",
        lambda ticker: {
            "ticker": ticker,
            "fair_price": 80.0,
            "upside_pct": 60.0,
            "vs_sector": {"pe": {"value": 25.0, "sector_median": 14.0}},
            "warnings": [],
        },
    )
    out = mod.position_proposal("MSFT")
    assert out["fair_value_price"] == 80.0
    assert out["upside_pct"] == 60.0
    assert out["vs_sector"]["pe"]["sector_median"] == 14.0
    assert not any("fair value" in w for w in out["warnings"])


@pytest.mark.django_db
def test_buy_over_fair_value_warns(company: Company, monkeypatch) -> None:
    record_verdict(_result(verdict="BUY"), source="hunt")
    monkeypatch.setattr(
        mod.fair_value,
        "fair_value",
        lambda ticker: {
            "ticker": ticker,
            "fair_price": 30.0,
            "upside_pct": -40.0,
            "vs_sector": {},
            "warnings": ["ancla única: precio objetivo de baja confianza"],
        },
    )
    out = mod.position_proposal("MSFT")
    assert any("comprando sobre fair value" in w for w in out["warnings"])
    assert any("ancla única" in w for w in out["warnings"])  # hereda warnings del ancla
