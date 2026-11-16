"""El horizonte 63 usa sesiones reales del calendario SPY."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.supply_chain.services.outcomes import measure_fast_track


@pytest.mark.django_db
def test_fast_horizon_63_uses_sessions() -> None:
    spy = Company.objects.create(ticker="SPY")
    company = Company.objects.create(ticker="H63")
    start = date(2026, 1, 5)
    for i in range(70):
        d = start + timedelta(days=i)
        DailyPrice.objects.create(company=spy, trade_date=d, close=100 + i, adj_close=100 + i)
        DailyPrice.objects.create(company=company, trade_date=d, close=200 + i)
    verdict = TribunalVerdict.objects.create(
        company=company,
        source="evaluate",
        verdict="BUY",
        rationale="r",
        model="m",
    )
    TribunalVerdict.objects.filter(pk=verdict.pk).update(
        created_at=datetime(2026, 1, 5, 12, tzinfo=UTC)
    )
    verdict.refresh_from_db()
    outcome = VerdictOutcome.objects.create(verdict=verdict)
    measure_fast_track(outcome, today=date(2026, 4, 30))
    outcome.refresh_from_db()
    assert "63" in outcome.fast_results
