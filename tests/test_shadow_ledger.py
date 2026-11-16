"""Shadow ledger v2: modelo, creación retro y reporte."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.db import IntegrityError

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict
from apps.tactics.models import ShadowTrade


@pytest.mark.django_db
def test_shadow_trade_is_unique_per_verdict_and_version() -> None:
    company = Company.objects.create(ticker="SHDW")
    verdict = TribunalVerdict.objects.create(
        company=company, source="evaluate", verdict="BUY", rationale="r", model="m"
    )
    kwargs = {
        "verdict": verdict,
        "company": company,
        "strategy_version": "v2",
        "signal_version": "v1",
        "mode": ShadowTrade.Mode.RETRO,
        "signal_date": date(2026, 9, 1),
        "entry_date": date(2026, 9, 2),
        "entry_price": 10,
        "shares": 100,
        "notional": 1000,
        "stop_price": 9,
        "tp_price": 12,
        "trail_after": 11,
    }
    ShadowTrade.objects.create(**kwargs)
    with pytest.raises(IntegrityError):
        ShadowTrade.objects.create(**kwargs)


@pytest.mark.django_db
def test_update_shadow_refreshes_adjusted_entry_fields() -> None:
    from apps.tactics.services.shadow import update_shadow

    company = Company.objects.create(ticker="SHUP")
    verdict = TribunalVerdict.objects.create(
        company=company, source="evaluate", verdict="BUY", rationale="r", model="m"
    )
    for i in range(-20, 11):
        d = date(2026, 9, 1) + timedelta(days=i)
        DailyPrice.objects.create(
            company=company,
            trade_date=d,
            open=10,
            high=11,
            low=9,
            close=10,
            adj_close=5,
            volume=1_000_000,
        )
    shadow = ShadowTrade.objects.create(
        verdict=verdict,
        company=company,
        strategy_version="v2",
        signal_version="v1",
        mode=ShadowTrade.Mode.RETRO,
        signal_date=date(2026, 9, 1),
        entry_date=date(2026, 9, 2),
        entry_price=10,
        shares=100,
        notional=1000,
        stop_price=9,
        tp_price=12,
        trail_after=11,
    )
    update_shadow(shadow, today=date(2026, 9, 10))
    assert float(shadow.entry_price) == pytest.approx(5.0025, rel=1e-4)
    assert float(shadow.notional) == pytest.approx(10_000, rel=0.02)
    assert float(shadow.stop_price) < 5
    assert float(shadow.tp_price) > 5


@pytest.mark.django_db
def test_create_retro_shadow_uses_next_open() -> None:
    from apps.tactics.services.shadow import create_retro_shadows

    company = Company.objects.create(ticker="SHAD")
    spy = Company.objects.create(ticker="SPY")
    for i in range(45):
        d = date(2026, 8, 1) + timedelta(days=i)
        DailyPrice.objects.create(company=company, trade_date=d, open=10, high=11, low=9, close=10)
        DailyPrice.objects.create(company=spy, trade_date=d, open=100, high=101, low=99, close=100)
    verdict = TribunalVerdict.objects.create(
        company=company, source="evaluate", verdict="BUY", rationale="r", model="m"
    )
    TribunalVerdict.objects.filter(pk=verdict.pk).update(created_at="2026-09-01T12:00:00Z")
    created = create_retro_shadows(start=date(2026, 9, 1), end=date(2026, 9, 30), gate=False)
    assert created == 1
    shadow = ShadowTrade.objects.get()
    assert shadow.signal_date < date(2026, 9, 1)
    assert shadow.entry_date > date(2026, 9, 1)
    assert shadow.entry_price >= 10
