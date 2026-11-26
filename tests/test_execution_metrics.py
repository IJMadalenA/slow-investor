"""Tests de la línea base de ejecución (etapa 00 del refactor experimental)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.portfolio.models import Position
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.tactics.models import TradeAutopsy, TradeBlueprint
from apps.tactics.services.execution_metrics import abort_cause, build_report

D = Decimal
NOW = timezone.now()


@pytest.fixture(autouse=True)
def nominal_equity(settings):
    settings.TACTICAL_NOMINAL_EQUITY = 10000


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="BASE", sic="3571")


def _outcome(company: Company, level: str = "BUY") -> VerdictOutcome:
    verdict = TribunalVerdict.objects.create(
        company=company, source="hunt", verdict=level, rationale="test"
    )
    return VerdictOutcome.objects.create(verdict=verdict, thesis_state="VIGENTE")


def _bp(outcome: VerdictOutcome, **overrides) -> TradeBlueprint:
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
    return TradeBlueprint.objects.create(outcome=outcome, **data)


def _age(bp: TradeBlueprint, days: int) -> None:
    TradeBlueprint.objects.filter(pk=bp.pk).update(created_at=NOW - timedelta(days=days))
    bp.refresh_from_db()


# --- tesoro -----------------------------------------------------------------


def test_treasury_degrades_without_broker_and_alerts_on_delta(db) -> None:
    report = build_report(30)
    assert report["treasury"]["status"] == "SIN_BROKER"
    assert report["treasury"]["delta_pct"] is None

    account = {
        "equity": D("5000"),
        "cash": D("2500"),
        "buying_power": D("5000"),
        "last_equity": D("4900"),
    }
    report = build_report(30, account=account)
    assert report["treasury"]["status"] == "OK"
    assert report["treasury"]["delta_pct"] == 100.0
    assert report["treasury"]["alert"] is True
    assert report["utilization"]["idle_pct"] == 50.0


# --- heat y ocupación -------------------------------------------------------


@pytest.mark.django_db
def test_heat_series_peak_and_days_above_cap(company: Company) -> None:
    live = _bp(
        _outcome(company),
        capital_at_risk=D("300.00"),
        oco_resolved_at=None,
    )
    resolved = _bp(
        _outcome(company),
        capital_at_risk=D("300.00"),
        oco_resolved_at=NOW - timedelta(days=10),
    )
    _age(live, 20)
    _age(resolved, 20)

    report = build_report(30, account={"equity": D("10000")})
    assert report["utilization"]["heat_now"] == 300.0
    assert report["utilization"]["heat_peak_pct"] == 6.0
    # Ambos vivos durante 10 días; 6% ≥ 90% del cap de 6%.
    assert report["utilization"]["days_above_90pct"] == 10


# --- clasificador de abortos ------------------------------------------------


@pytest.mark.parametrize(
    ("message", "cause"),
    [
        ("sin ATR: datos de precios insuficientes", "datos"),
        ("límite de calor de cartera alcanzado", "heat"),
        ("veto del Juez: posición desproporcionada", "compuerta_b"),
        ("sin acciones dimensionables", "sizing/cap"),
        ("sin ancla fundamental disponible", "valoracion"),
        ("motivo nuevo no clasificado", "otro"),
    ],
)
def test_abort_cause(message: str, cause: str) -> None:
    assert abort_cause(message) == cause


# --- fills del LIMIT --------------------------------------------------------


@pytest.mark.django_db
def test_fill_simulation_gap_and_distance(company: Company) -> None:
    created = (NOW - timedelta(days=10)).date()
    for offset, low in ((9, 99.0), (8, 98.0), (7, 97.0), (6, 96.0), (5, 95.0)):
        DailyPrice.objects.create(
            company=company,
            trade_date=created + timedelta(days=10 - offset),
            low=low,
        )

    filled = _bp(_outcome(company), limit_price=D("98.7500"))
    pending = _bp(
        _outcome(company),
        limit_price=D("99.5000"),
        order_status=TradeBlueprint.OrderStatus.PLACED,
    )
    _age(filled, 10)
    _age(pending, 10)

    fills = build_report(30, account={"equity": D("10000")})["fills"]
    assert fills["evaluable"] == 2
    assert fills["fill_real"] == 1
    assert fills["fill_rate_real_pct"] == 50.0
    assert fills["fill_sim5_pct"] == 100.0
    assert fills["fill_gap_pp"] == 50.0
    assert fills["median_days_to_fill"] == 1.5
    assert fills["median_distance_atr"] == 0.35


@pytest.mark.django_db
def test_fill_distance_uses_market_close_not_entry(company: Company) -> None:
    created = (NOW - timedelta(days=10)).date()
    DailyPrice.objects.create(company=company, trade_date=created, low=99.0, close=100.0)
    for i in range(1, 7):
        DailyPrice.objects.create(
            company=company, trade_date=created + timedelta(days=i), low=99.0, close=99.0
        )

    bp = _bp(_outcome(company), limit_price=D("98.7500"))
    _age(bp, 10)

    fills = build_report(30, account={"equity": D("10000")})["fills"]
    # (cierre 100 - límite 98.75) / ATR 2.5 = 0.5; entry_price daría 0.
    assert fills["median_distance_atr"] == 0.5


# --- resultados por causa ---------------------------------------------------


@pytest.mark.django_db
def test_results_tp_sl_and_trinquete(company: Company) -> None:
    cases = (
        ("TP", D("110.0000"), TradeAutopsy.Classification.TP),
        ("SL", D("95.0000"), TradeAutopsy.Classification.CORRECTO),
        ("SL", D("104.0000"), TradeAutopsy.Classification.TRINQUETE),
    )
    for i, (kind, exit_price, classification) in enumerate(cases):
        outcome = _outcome(company)
        position = Position.objects.create(
            company=company,
            average_buy_price=D("100.0000"),
            shares=D("10.0000"),
            entry_date=(NOW - timedelta(days=25)).date(),
            status=Position.Status.CLOSED,
        )
        bp = _bp(
            outcome,
            exit_kind=kind,
            exit_price=exit_price,
            sl_price=(
                D("101.0000")
                if classification == TradeAutopsy.Classification.TRINQUETE
                else D("95.0000")
            ),
            position=position,
            oco_resolved_at=NOW - timedelta(days=5),
        )
        _age(bp, 20 + i)
        TradeAutopsy.objects.create(
            position=position,
            company=company,
            exit_kind=kind,
            exit_price=exit_price,
            classification=classification,
        )

    results = build_report(30, account={"equity": D("10000")})["results"]
    assert results["n"] == 3
    assert results["tp"] == 1
    assert results["sl"] == 2
    assert results["win_rate_pct"] == 66.67
    assert results["avg_win_pct"] == 7.0
    assert results["avg_loss_pct"] == -5.0
    assert results["expectancy_pct"] == 3.0
    assert results["classifications"]["trinquete"] == 1
    assert results["mean_r"] == 0.6


# --- solo lectura -----------------------------------------------------------


@pytest.mark.django_db
def test_report_never_writes(company: Company) -> None:
    _bp(_outcome(company))
    before = (
        TradeBlueprint.objects.count(),
        SystemEvent.objects.count(),
        Position.objects.count(),
    )
    build_report(30)
    after = (
        TradeBlueprint.objects.count(),
        SystemEvent.objects.count(),
        Position.objects.count(),
    )
    assert before == after
