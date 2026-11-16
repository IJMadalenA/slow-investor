"""Corte point-in-time de sesiones para señales."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from apps.market.models import DailyPrice
from apps.market.services.sessions import first_session_on_or_after, signal_session


@pytest.mark.django_db
def test_signal_session_uses_previous_close_before_cutoff() -> None:
    from apps.filings.models import Company

    spy = Company.objects.create(ticker="SPY")
    for d in (date(2026, 11, 12), date(2026, 11, 13)):
        DailyPrice.objects.create(company=spy, trade_date=d, close=100)

    assert signal_session(datetime(2026, 11, 13, 12, tzinfo=UTC)) == date(2026, 11, 12)
    assert signal_session(datetime(2026, 11, 13, 22, tzinfo=UTC)) == date(2026, 11, 13)


@pytest.mark.django_db
def test_signal_session_weekend_falls_back_to_friday() -> None:
    from apps.filings.models import Company

    spy = Company.objects.create(ticker="SPY")
    DailyPrice.objects.create(company=spy, trade_date=date(2026, 11, 13), close=100)

    assert signal_session(datetime(2026, 11, 14, 22, tzinfo=UTC)) == date(2026, 11, 13)
    assert signal_session(datetime(2026, 11, 14, 12, tzinfo=UTC)) == date(2026, 11, 13)


@pytest.mark.django_db
def test_first_session_after_month_start_weekend() -> None:
    from apps.filings.models import Company

    spy = Company.objects.create(ticker="SPY")
    DailyPrice.objects.create(company=spy, trade_date=date(2026, 7, 31), close=100)
    DailyPrice.objects.create(company=spy, trade_date=date(2026, 8, 3), close=100)

    assert first_session_on_or_after(date(2026, 8, 1)) == date(2026, 8, 3)
