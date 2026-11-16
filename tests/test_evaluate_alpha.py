"""El baseline exporta alpha vs SPY por dirección y versión."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from django.core.management import call_command

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome


@pytest.mark.django_db
def test_evaluate_alpha_writes_json(tmp_path) -> None:
    spy = Company.objects.create(ticker="SPY")
    company = Company.objects.create(ticker="ALFA")
    start = date(2026, 1, 5)
    for i in range(70):
        d = start + timedelta(days=i)
        DailyPrice.objects.create(company=spy, trade_date=d, close=100, adj_close=100)
        DailyPrice.objects.create(company=company, trade_date=d, close=100 + i * 10 / 63)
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
    VerdictOutcome.objects.create(verdict=verdict)
    out = tmp_path / "alpha.json"
    call_command("evaluate_alpha", "--output", str(out))
    payload = json.loads(out.read_text())
    assert payload["buy"]["n"] == 1
    assert payload["buy"]["median"] == pytest.approx(10.0)
