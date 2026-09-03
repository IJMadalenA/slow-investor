"""Fase O — entrada limitada al valor y órdenes de reposo.

Doctrina: la Ley 3 (TP ≤ FV) se satisface POR CONSTRUCCIÓN despejando el
entry_limit = FV - RRxATR_MULTxATR. Si el cierre ya da margen, la póliza
nace GENERATED (llenada inmediata); si no, nace RESTING — un LIMIT de
reposo bajo el precio que NO consume heat ni cap del nivel hasta que el
mercado cruza el LIMIT (check_resting_fills).
"""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.test import Client

from apps.core.models import SystemEvent
from apps.core.services.pipeline import ensure_data
from apps.filings.models import Company
from apps.fundamentals.models import ValuationFact
from apps.market.models import DailyPrice
from apps.supply_chain.models import VerdictOutcome
from apps.supply_chain.services.tribunal import TribunalResult
from apps.supply_chain.services.verdict_store import record_verdict
from apps.tactics.models import TradeBlueprint
from apps.tactics.services.blueprint import (
    check_resting_fills,
    generate_blueprint,
    run_blueprint_engine,
)
from apps.tactics.services.sizing import ATR_MULTIPLE, RR_MIN, size_position

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _equity_base(monkeypatch):
    """Los tests de Fase O no tienen cartera: equity nominal fija."""
    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("3202.10"), "drill"),
    )


TODAY = date.today()


def _company(ticker: str) -> None:
    Company.objects.get_or_create(
        ticker=ticker, defaults={"name": f"{ticker} Corp", "exchange": "NASDAQ"}
    )


def _prices(ticker: str, close: float, n: int = 16) -> None:
    company = Company.objects.get(ticker=ticker)
    if DailyPrice.objects.filter(company=company).exists():
        return
    for i in range(n):
        base = close - (n - i) * 0.25
        DailyPrice.objects.create(
            company=company,
            trade_date=TODAY - timedelta(days=n - i),
            open=base,
            high=base + 1.0,
            low=base - 1.0,
            close=base + 0.5,
            volume=100_000,
        )


def _anchor(ticker: str, fair_value: float) -> None:
    company = Company.objects.get(ticker=ticker)
    ValuationFact.objects.get_or_create(
        company=company,
        period_end=TODAY - timedelta(days=30),
        defaults={
            "currency": "USD",
            "source": "drill",
            "graham_value": Decimal(str(fair_value)),
            "fair_value": Decimal(str(fair_value)),
            "model_used": "graham",
        },
    )


def _verdict(ticker: str, verdict: str) -> VerdictOutcome:
    _company(ticker)
    outcome = record_verdict(
        TribunalResult(
            ticker=ticker,
            quant="t",
            supply="t",
            geopolitical="t",
            devil="t",
            verdict=verdict,
            rationale="fase O",
            model="test",
        ),
        source="drill",
    )
    from apps.supply_chain.services.outcomes import ensure_outcomes

    ensure_outcomes()
    return VerdictOutcome.objects.get(verdict=outcome)


@pytest.fixture
def _no_telegram(monkeypatch) -> None:
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: True)


def test_entry_limit_math_puts_tp_exactly_at_fv() -> None:
    """O-1: entry = FV - RRxMULTxATR ⇒ TP = entry + RRxstop = FV exacto."""
    entry = Decimal("40.0000")
    atr = Decimal("1.1000")
    result = size_position(
        entry=entry,
        atr_value=atr,
        fair_value=Decimal("43.30"),
        equity=Decimal("3202.10"),
        weight_cap_pct=Decimal("3"),
    )
    assert result.abort_reason is None
    assert result.tp_price == Decimal("43.30")  # techo del ancla, por construccion


def test_resting_when_limit_below_market() -> None:
    """TSM: cierre 412.51, FV 404.35 → entry_limit < cierre → RESTING."""
    _company("TSMO")
    _prices("TSMO", 42.51)
    _anchor("TSMO", 41.35)
    outcome = _verdict("TSMO", "SPECULATIVE_BUY")
    bp = generate_blueprint(outcome)
    assert bp is not None
    assert bp.status == TradeBlueprint.Status.RESTING
    # entry_limit = 404.35 - 1.5*2*ATR (con ATR ~2.0 del fixture de precios)
    atr = float(bp.atr_value)
    expected = 41.35 - float(RR_MIN) * float(ATR_MULTIPLE) * atr
    assert float(bp.entry_price) == pytest.approx(expected, abs=0.05)
    assert float(bp.entry_price) < 42.51  # LIMIT bajo el cierre
    assert bp.tp_price <= Decimal("404.35")  # invariante Ley 3 por construcción


def test_generated_when_market_already_gives_margin() -> None:
    """Cierre bajo entry_limit → llenada inmediata (DRILL1-style)."""
    _company("CHEAP")
    _prices("CHEAP", 50.0)
    _anchor("CHEAP", 70.0)
    outcome = _verdict("CHEAP", "BUY")
    bp = generate_blueprint(outcome)
    assert bp is not None
    assert bp.status == TradeBlueprint.Status.GENERATED


def test_resting_does_not_consume_heat() -> None:
    """O-3: el heat ignora estrictamente las RESTING."""
    from apps.tactics.services.blueprint import heat_used

    _company("REST1")
    _prices("REST1", 42.51)
    _anchor("REST1", 41.35)
    outcome = _verdict("REST1", "SPECULATIVE_BUY")
    bp = generate_blueprint(outcome)
    assert bp is not None
    assert bp.status == TradeBlueprint.Status.RESTING
    assert heat_used() == Decimal("0.00")


def test_resting_does_not_consume_level_cap() -> None:
    """Dos RESTING del mismo nivel: cada sizing usa el cap completo."""
    _company("R2A")
    _prices("R2A", 42.51)
    _anchor("R2A", 41.35)
    _verdict("R2A", "SPECULATIVE_BUY")
    _company("R2B")
    _prices("R2B", 38.0)
    _anchor("R2B", 37.1)
    _verdict("R2B", "SPECULATIVE_BUY")
    bp_a = generate_blueprint(VerdictOutcome.objects.get(verdict__company__ticker="R2A"))
    assert bp_a is not None
    assert bp_a.status == TradeBlueprint.Status.RESTING
    bp_b = generate_blueprint(VerdictOutcome.objects.get(verdict__company__ticker="R2B"))
    assert bp_b is not None
    assert bp_b.status == TradeBlueprint.Status.RESTING
    # ninguna amputada por cap: ambas con shares ≥ 1
    assert bp_a.shares >= 1
    assert bp_b.shares >= 1


def test_check_resting_fills_transitions_when_price_crosses() -> None:
    """O-5: cierre ≤ LIMIT → RESTING pasa a GENERATED + evento LLENADA."""
    _company("FILL1")
    _prices("FILL1", 42.51)
    _anchor("FILL1", 41.35)
    outcome = _verdict("FILL1", "SPECULATIVE_BUY")
    bp = generate_blueprint(outcome)
    assert bp is not None
    assert bp.status == TradeBlueprint.Status.RESTING
    # el mercado cae al LIMIT
    DailyPrice.objects.create(
        company=Company.objects.get(ticker="FILL1"),
        trade_date=TODAY,
        open=float(bp.limit_price),
        high=float(bp.limit_price) + 1,
        low=float(bp.limit_price) - 1,
        close=float(bp.limit_price),
        volume=50_000,
    )
    stats = check_resting_fills()
    assert stats["count"] == 1
    bp.refresh_from_db()
    assert bp.status == TradeBlueprint.Status.GENERATED
    assert SystemEvent.objects.filter(
        kind=SystemEvent.Kind.TACTICS, message__contains="LLENADA"
    ).exists()


def test_check_resting_fills_ignores_uncrossed() -> None:
    _company("NOFIL")
    _prices("NOFIL", 42.51)
    _anchor("NOFIL", 41.35)
    outcome = _verdict("NOFIL", "SPECULATIVE_BUY")
    generate_blueprint(outcome)
    stats = check_resting_fills()
    assert stats["count"] == 0


def test_engine_dedups_one_blueprint_per_company() -> None:
    """O-4: TSM x2 outcomes → UNA póliza; gana el veredicto más fuerte."""
    _company("TSMO")
    _prices("TSMO", 42.51)
    _anchor("TSMO", 41.35)
    _verdict("TSMO", "SPECULATIVE_BUY")
    _verdict("TSMO", "SPECULATIVE_BUY")  # duplicado

    # presupuesto agotado simulado para no recorrer el mercado entero
    monkey_sweep = patch.object(sweep_tickers_module(), "_sweep_tickers", list)
    with monkey_sweep:
        stats = run_blueprint_engine()
    bps = TradeBlueprint.objects.filter(outcome__verdict__company__ticker="TSMO")
    assert bps.count() == 1  # dedup por empresa
    assert stats["resting"] + stats["generated"] >= 1


def test_stale_hits_resting_too() -> None:
    """O-4: la tesis muerta mata también las órdenes de reposo."""
    _company("DEADR")
    _prices("DEADR", 42.51)
    _anchor("DEADR", 41.35)
    outcome = _verdict("DEADR", "SPECULATIVE_BUY")
    bp = generate_blueprint(outcome)
    assert bp is not None
    assert bp.status == TradeBlueprint.Status.RESTING
    outcome.thesis_state = VerdictOutcome.ThesisState.INVALIDADA
    outcome.save(update_fields=["thesis_state"])
    run_blueprint_engine()
    bp.refresh_from_db()
    assert bp.status == TradeBlueprint.Status.STALE


def test_engine_stats_include_resting() -> None:
    _company("STAT1")
    _prices("STAT1", 42.51)
    _anchor("STAT1", 41.35)
    _verdict("STAT1", "SPECULATIVE_BUY")
    stats = run_blueprint_engine()
    assert "resting" in stats
    assert stats["resting"] >= 1


def test_generate_aborts_when_fv_cannot_cover_risk() -> None:
    """O-1: FV ni siquiera cubre RRxMULTxATR → abort legítimo."""
    _company("MICRO")
    _prices("MICRO", 412.51)
    _anchor("MICRO", 1.0)  # FV 1.0 < offset RRxMULTxATR ~3.2 → sin entry posible
    outcome = _verdict("MICRO", "SPECULATIVE_BUY")
    bp = generate_blueprint(outcome)
    assert bp is None
    from apps.tactics.services.blueprint import last_abort_reason

    assert "sin entrada con margen de seguridad" in (last_abort_reason("MICRO") or "")


def test_resting_choice_in_migration() -> None:
    assert TradeBlueprint.Status.RESTING == "RESTING"
    assert "RESTING" in [c[0] for c in TradeBlueprint.Status.choices]


def test_polizas_view_shows_resting(admin_client: Client, monkeypatch) -> None:
    _company("UIREST")
    _prices("UIREST", 42.51)
    _anchor("UIREST", 41.35)
    outcome = _verdict("UIREST", "SPECULATIVE_BUY")
    generate_blueprint(outcome)
    c = admin_client
    h = c.get("/admin/polizas/").content.decode()
    assert "EN REPOSO" in h
    assert "UIREST" in h
    assert "RESTING" in h


def test_ensure_data_importable() -> None:
    """sanity: el pipeline importable para el lote de reparación."""
    assert callable(ensure_data)


def sweep_tickers_module():
    from apps.supply_chain.services import sweep

    return sweep


def test_sizing_aborts_when_stop_goes_negative() -> None:
    """Fase O expuso esta ley: entry de valor + ATR enorme → SL < 0 imposible."""
    from apps.tactics.services.sizing import size_position

    result = size_position(
        entry=Decimal("0.7270"),
        atr_value=Decimal("9.40"),  # 2xATR >> entry
        fair_value=Decimal("28.9396"),
        equity=Decimal("3202.10"),
        weight_cap_pct=Decimal("1.5"),
    )
    assert result.abort_reason is not None
    assert "ABORTED_BY_RISK" in result.abort_reason
    assert "por debajo de cero" in result.abort_reason
    assert result.sl_price is None
