from datetime import date

import pytest
from django.core.management import call_command

from apps.market.models import DailyPrice
from apps.market.services.adjust import adjusted_closes


def test_adjusted_closes_applies_dividend_to_prior_days():
    prices = [(date(2026, 1, 1), 100.0), (date(2026, 1, 2), 101.0)]
    out = adjusted_closes(prices, [(date(2026, 1, 2), 1.0)])
    # El dividendo se imputa al cierre anterior al ex-date, no al ex-date.
    assert out[0][1] == 99.0
    assert out[1][1] == 101.0


def test_adjusted_closes_ignores_degenerate_dividend():
    prices = [(date(2026, 1, 1), 10.0)]
    out = adjusted_closes(prices, [(date(2026, 1, 1), 20.0)])
    assert out == [(date(2026, 1, 1), 10.0)]


@pytest.mark.django_db
def test_backfill_refreshes_non_dividend_adj_close() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="NODIV")
    DailyPrice.objects.create(
        company=company,
        trade_date=date(2026, 1, 2),
        open=100,
        high=101,
        low=99,
        close=100,
        adj_close=50,
    )
    call_command("backfill_adj_close", ticker="NODIV")
    row = DailyPrice.objects.get(company=company)
    assert row.adj_close == pytest.approx(100.0)
