"""Backtest v2: calendario y métricas base."""

from __future__ import annotations

from datetime import date

import pytest

from apps.tactics.services.backtest_v2 import metrics, monthly_dates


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
