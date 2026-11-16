"""Alpha contra SPY con precios ajustados y ventana de sesiones."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.services.alpha import (
    bootstrap_ci,
    price_on,
    sessions_after,
    spy_return,
)


def _spy() -> Company:
    return Company.objects.create(ticker="SPY")


@pytest.mark.django_db
def test_spy_return_prefers_adj_close() -> None:
    spy = _spy()
    DailyPrice.objects.create(company=spy, trade_date=date(2026, 9, 2), close=100, adj_close=100)
    DailyPrice.objects.create(company=spy, trade_date=date(2026, 11, 13), close=110, adj_close=105)
    assert spy_return(date(2026, 9, 2), date(2026, 11, 13)) == pytest.approx(0.05)


@pytest.mark.django_db
def test_spy_return_none_without_spy() -> None:
    assert spy_return(date(2026, 9, 2), date(2026, 11, 13)) is None


@pytest.mark.django_db
def test_sessions_after_counts_trading_rows() -> None:
    spy = _spy()
    start = date(2026, 1, 1)
    for i in range(5):
        DailyPrice.objects.create(company=spy, trade_date=start + timedelta(days=i), close=100)
    assert sessions_after(start, 3) == start + timedelta(days=3)
    assert sessions_after(start, 10) is None


@pytest.mark.django_db
def test_sessions_after_non_session_start_counts_first_as_one() -> None:
    spy = _spy()
    for d in (date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)):
        DailyPrice.objects.create(company=spy, trade_date=d, close=100)
    assert sessions_after(date(2026, 1, 3), 1) == date(2026, 1, 5)
    assert sessions_after(date(2026, 1, 5), 1) == date(2026, 1, 6)


@pytest.mark.django_db
def test_price_on_does_not_use_future_for_base() -> None:
    spy = _spy()
    DailyPrice.objects.create(company=spy, trade_date=date(2026, 1, 6), close=100)
    assert price_on("SPY", date(2026, 1, 5), allow_future=False) is None
    assert price_on("SPY", date(2026, 1, 5)) == pytest.approx(100)


def test_bootstrap_ci_is_deterministic() -> None:
    values = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert bootstrap_ci(values, seed=7) == bootstrap_ci(values, seed=7)
