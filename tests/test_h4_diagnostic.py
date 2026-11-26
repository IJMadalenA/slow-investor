"""Tests del diagnóstico H4: muro de valoración (4A) y geometría (4B)."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.tactics.models import TradeBlueprint
from apps.tactics.services.h4_diagnostic import (
    Trade,
    _cell,
    build_aborts,
    build_report,
)

D = Decimal
TODAY = timezone.localdate()
BASE = TODAY - timedelta(days=80)
START = TODAY - timedelta(days=90)


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="H4", sic="3571")


def _aware(day) -> datetime:
    return timezone.make_aware(datetime.combine(day, time(12)))


def _bars(company: Company, closes: list[float], start=BASE) -> None:
    for i, close in enumerate(closes):
        DailyPrice.objects.create(
            company=company,
            trade_date=start + timedelta(days=i),
            open=close,
            high=close + 1,
            low=close - 1,
            close=close,
            volume=1000,
        )


def _event(company: Company | None, when, message="sin margen de seguridad: precio >= fv"):
    event = SystemEvent.objects.create(
        kind=SystemEvent.Kind.TACTICS,
        company=company,
        message=message,
        dedup_key=f"TACTICS:{company.ticker if company else 'none'}:ABORT:{when.isoformat()}",
    )
    SystemEvent.objects.filter(pk=event.pk).update(created_at=_aware(when))
    event.refresh_from_db()
    return event


def _outcome(company: Company) -> VerdictOutcome:
    verdict = TribunalVerdict.objects.create(
        company=company, source="hunt", verdict="BUY", rationale="test"
    )
    return VerdictOutcome.objects.create(verdict=verdict, thesis_state="VIGENTE")


def _bp(outcome: VerdictOutcome, created, **overrides) -> TradeBlueprint:
    data = {
        "atr_value": D("2.5000"),
        "atr_period": 14,
        "atr_multiple": D("2.00"),
        "entry_price": D("100.0000"),
        "fair_value_price": D("120.0000"),
        "equity_value": D("10000.00"),
        "risk_pct": D("1.00"),
        "sl_price": D("95.0000"),
        "stop_distance": D("5.0000"),
        "tp_price": D("107.5000"),
        "shares": 10,
        "capital_at_risk": D("50.00"),
        "position_value": D("1000.00"),
        "limit_price": D("98.7500"),
        "entry_tif": TradeBlueprint.TIF.GTC,
        "order_status": TradeBlueprint.OrderStatus.FILLED,
    }
    data.update(overrides)
    blueprint = TradeBlueprint.objects.create(outcome=outcome, **data)
    TradeBlueprint.objects.filter(pk=blueprint.pk).update(created_at=_aware(created))
    blueprint.refresh_from_db()
    return blueprint


# --- 4A ---------------------------------------------------------------------


@pytest.mark.django_db
def test_aborts_measure_forward_and_hypothetical(company: Company) -> None:
    pre = [100.0] * 20
    post = [100 + i * 0.35 for i in range(1, 36)]
    _bars(company, pre + post)
    _event(company, BASE + timedelta(days=19))

    report = build_aborts(START)

    assert report["evaluated"] == 1
    assert report["ret_15"]["median"] > 0
    assert report["mfe_30"]["median"] >= 10.0
    assert report["touch_plus_10_pct"] == 100.0
    # ATR plano = 2.00 → SL 96, TP 106; el precio sube y toca TP.
    assert report["hypothetical"]["expectancy_r"] == 1.5
    assert report["hypothetical"]["total_r"] == 1.5


@pytest.mark.django_db
def test_aborts_count_events_without_company() -> None:
    _event(None, BASE + timedelta(days=19))

    report = build_aborts(START)

    assert report["n"] == 1
    assert report["sin_company"] == 1
    assert report["status"] == "SIN_DATOS"


@pytest.mark.django_db
def test_abort_cohort_beats_operated_control(company: Company) -> None:
    other = Company.objects.create(ticker="CTRL", sic="3571")
    _bars(company, [100.0] * 20 + [100 + i * 0.35 for i in range(1, 36)])
    _bars(other, [100.0] * 55)
    _event(company, BASE + timedelta(days=19))
    _bp(
        _outcome(other),
        BASE + timedelta(days=19),
        broker_filled_avg_price=D("100.0000"),
        exit_price=D("100.0000"),
    )

    report = build_aborts(START)

    assert report["ret_15"]["median"] > report["control"]["ret_15"]["median"]
    assert report["control"]["n"] == 1
    assert report["control"]["actual_expectancy_r"] == 0.0


# --- 4B ---------------------------------------------------------------------


def test_cell_tp_third_bar_is_rr() -> None:
    future = (
        (BASE, 101.0, 99.0, 100.0),
        (BASE + timedelta(days=1), 101.0, 99.0, 100.0),
        (BASE + timedelta(days=2), 107.0, 99.0, 100.0),
    )
    cell = _cell([Trade(BASE, 100.0, 2.0, future)], 2.0, 1.5, START, kind="atr")

    assert cell["expectancy_r"] == 1.5
    assert cell["win_rate_pct"] == 100.0


def test_cell_same_bar_tie_goes_to_sl() -> None:
    future = ((BASE, 107.0, 95.0, 100.0),)
    cell = _cell([Trade(BASE, 100.0, 2.0, future)], 2.0, 1.5, START, kind="atr")

    assert cell["expectancy_r"] == -1.0
    assert cell["win_rate_pct"] == 0.0


def test_cell_time_stop_counts() -> None:
    future = tuple((BASE + timedelta(days=i), 101.0, 99.0, 100.0) for i in range(60))
    cell = _cell([Trade(BASE, 100.0, 2.0, future)], 2.0, 1.5, START, kind="atr")

    assert cell["pct_time_stop"] == 100.0
    assert cell["expectancy_r"] == 0.0


def test_cell_rejects_psychological_ruin() -> None:
    future = ((BASE, 101.0, 94.0, 95.0),)
    trades = [Trade(BASE + timedelta(days=i), 100.0, 2.0, future) for i in range(21)]

    cell = _cell(trades, 2.0, 1.5, START, kind="atr")

    assert cell["max_consecutive_losses"] == 21
    assert cell["win_rate_pct"] == 0.0
    assert cell["viable"] is False


# --- integración ------------------------------------------------------------


@pytest.mark.django_db
def test_report_is_read_only(company: Company) -> None:
    _bars(company, [100.0] * 30)
    before = (
        TradeBlueprint.objects.count(),
        SystemEvent.objects.count(),
        DailyPrice.objects.count(),
    )

    report = build_report(30)

    after = (
        TradeBlueprint.objects.count(),
        SystemEvent.objects.count(),
        DailyPrice.objects.count(),
    )
    assert before == after
    assert report["aborts"]["status"] == "SIN_DATOS"
    assert report["geometry"]["status"] == "SIN_DATOS"
