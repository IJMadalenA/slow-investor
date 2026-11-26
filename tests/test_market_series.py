"""Fase 0 del H5: backfill idempotente y gate de cobertura."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from apps.market.models import MarketSeries
from apps.market.services import market_series
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services.tribunal import TribunalResult
from apps.supply_chain.services.verdict_store import record_verdict


def _verdict(ticker: str) -> TribunalVerdict:
    record_verdict(
        TribunalResult(
            ticker=ticker,
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="BUY",
            rationale="sentencia",
            model="test-model",
        ),
        source="hunt",
    )
    return TribunalVerdict.objects.filter(company__ticker=ticker).latest("created_at")


def _set_date(row: TribunalVerdict, value: date) -> None:
    TribunalVerdict.objects.filter(pk=row.pk).update(
        created_at=datetime(value.year, value.month, value.day, 12, tzinfo=UTC)
    )


@pytest.mark.django_db
def test_backfill_is_idempotent(monkeypatch) -> None:
    rows = [
        {"date": date(2026, 9, 4), "close": 100.0},
        {"date": date(2026, 9, 8), "close": 101.0},
    ]
    monkeypatch.setattr(market_series, "fetch_historical", lambda *a, **k: rows)

    first = market_series.backfill(("SPY",), years=1)
    second = market_series.backfill(("SPY",), years=1)

    assert first["created"] == 2
    assert second["created"] == 0
    assert MarketSeries.objects.filter(symbol="SPY").count() == 2


@pytest.mark.django_db
def test_coverage_anchors_to_previous_session() -> None:
    for symbol in market_series.REQUIRED:
        MarketSeries.objects.create(symbol=symbol, trade_date=date(2026, 9, 4), close=100.0)

    near = _verdict("NEAR")
    _set_date(near, date(2026, 9, 7))  # lunes: 3 días desde el viernes
    far = _verdict("FAR")
    _set_date(far, date(2026, 9, 10))  # jueves: 6 días, fuera de tolerancia

    report = market_series.coverage()

    assert report["buy_rows"] == 2
    assert report["trades"] == 1
    assert report["dates"] == 1
    assert report["coverage_pct"] == 50.0
    assert report["gate"]["passes"] is False


@pytest.mark.django_db
def test_gate_needs_trades_and_dates(monkeypatch) -> None:
    assert market_series.MIN_TRADES == 300
    for symbol in market_series.REQUIRED:
        MarketSeries.objects.create(symbol=symbol, trade_date=date(2026, 9, 4), close=100.0)
    _set_date(_verdict("ONE"), date(2026, 9, 4))

    monkeypatch.setattr(market_series, "MIN_TRADES", 1)
    monkeypatch.setattr(market_series, "MIN_DATES", 2)
    assert market_series.coverage()["gate"]["passes"] is False

    monkeypatch.setattr(market_series, "MIN_DATES", 1)
    assert market_series.coverage()["gate"]["passes"] is True
