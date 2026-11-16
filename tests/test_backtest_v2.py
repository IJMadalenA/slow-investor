"""Backtest v2: calendario y métricas base."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from apps.tactics.services.backtest_v2 import metrics, monthly_dates, run_period


@pytest.mark.django_db
def test_monthly_dates_uses_spy_calendar() -> None:
    from apps.filings.models import Company
    from apps.market.models import DailyPrice

    spy = Company.objects.create(ticker="SPY")
    for d in (date(2026, 1, 2), date(2026, 1, 5), date(2026, 2, 2)):
        DailyPrice.objects.create(company=spy, trade_date=d, close=100)
    assert monthly_dates(date(2026, 1, 1), date(2026, 2, 28)) == [
        date(2026, 1, 2),
        date(2026, 2, 2),
    ]


def test_metrics_empty_is_zero() -> None:
    out = metrics([], [], 100_000, 100_000)
    assert out["n_trades"] == 0
    assert out["total_return_pct"] == 0.0


def test_metrics_profit_factor_is_dollar_weighted() -> None:
    trades = [
        {"pnl_pct": 10.0, "entry_price": 10.0, "exit_price": 11.0, "shares": 100.0},
        {"pnl_pct": -5.0, "entry_price": 100.0, "exit_price": 95.0, "shares": 10.0},
    ]
    # Retornos: 10/5 = 2.0; dólares: 100/25 = 4.0. El notional distinto
    # distingue la ponderación monetaria de la media de porcentajes.
    trades[1]["shares"] = 5.0
    out = metrics(trades, [], 100_000, 100_000)
    assert out["profit_factor"] == pytest.approx(4.0)


@pytest.mark.django_db
def test_run_period_enters_after_signal_and_closes() -> None:
    from apps.filings.models import Company
    from apps.market.models import DailyPrice

    spy = Company.objects.create(ticker="SPY")
    company = Company.objects.create(ticker="BT")
    start = date(2026, 1, 5)
    days = [
        date(2025, 12, 1) + timedelta(days=i)
        for i in range(120)
        if (date(2025, 12, 1) + timedelta(days=i)).weekday() < 5
    ]
    for day in days:
        DailyPrice.objects.create(
            company=spy, trade_date=day, open=100, high=101, low=99, close=100, adj_close=100
        )
        DailyPrice.objects.create(
            company=company,
            trade_date=day,
            open=10,
            high=10.5,
            low=9.5,
            close=10,
            adj_close=5,
            volume=1_000_000,
        )
    panel = {
        start: [
            {
                "company_id": company.id,
                "ticker": "BT",
                "score": 90.0,
                "passed": True,
            }
        ]
    }
    out = run_period(panel, start, date(2026, 3, 31), 80, initial=100_000)
    assert out["metrics"]["n_trades"] == 1
    assert out["trades"][0]["entry_date"] > str(start)
    assert out["trades"][0]["entry_price"] == pytest.approx(5.0025, rel=1e-4)
    assert out["trades"][0]["exit_kind"] in {"SL", "TP", "TIME"}
