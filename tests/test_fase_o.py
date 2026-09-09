"""Fase O — entrada limitada al valor y órdenes de reposo.

Doctrina: la Ley 3 (TP ≤ FV) se satisface POR CONSTRUCCIÓN despejando el
entry_limit = FV - RRxATR_MULTxATR. Si el cierre ya da margen, la póliza
nace GENERATED (llenada inmediata); si no, nace RESTING — un LIMIT de
reposo bajo el precio que NO consume heat ni cap del nivel hasta que el
mercado cruza el LIMIT (check_resting_fills).
"""

from decimal import Decimal
from unittest.mock import patch

import pytest
from django.test import Client

from apps.core.models import SystemEvent
from apps.core.services.pipeline import ensure_data
from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import VerdictOutcome
from apps.tactics.models import TradeBlueprint
from apps.tactics.services.blueprint import (
    check_resting_fills,
    generate_blueprint,
    run_blueprint_engine,
)
from apps.tactics.services.sizing import size_position
from tests.tactics_helpers import (
    TODAY,
)
from tests.tactics_helpers import (
    make_anchor as _anchor,
)
from tests.tactics_helpers import (
    make_company as _company,
)
from tests.tactics_helpers import (
    make_prices as _prices,
)
from tests.tactics_helpers import (
    make_verdict as _verdict,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _equity_base(monkeypatch):
    """Los tests de Fase O no tienen cartera: equity nominal fija."""
    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("3202.10"), "drill"),
    )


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
    """Reapertura Táctica: cierre ~43, FV 50 → LIMIT = cierre - 0.5xATR →
    RESTING esperando el dip intradiario (el ancla está por encima)."""
    _company("TSMO")
    _prices("TSMO", 42.51)
    _anchor("TSMO", 50.0)
    outcome = _verdict("TSMO", "SPECULATIVE_BUY")
    bp = generate_blueprint(outcome)
    assert bp is not None
    assert bp.status == TradeBlueprint.Status.RESTING
    # entry = cierre - 0.5xATR (el ATR real lo da el propio blueprint)
    atr = float(bp.atr_value)
    expected = 42.76 - 0.5 * atr  # cierre del fixture
    assert float(bp.entry_price) == pytest.approx(expected, abs=0.05)
    assert float(bp.entry_price) < 42.76  # LIMIT una pizca bajo el cierre
    assert bp.tp_price <= Decimal("50.0")  # invariante Ley 3 intacto


def test_big_margin_still_waits_for_the_dip() -> None:
    """Reapertura Táctica: margen grande NO compra a mercado — el GENERATED
    (perseguir precio) murió. El LIMIT espera el dip de 0.5xATR en reposo."""
    _company("CHEAP")
    _prices("CHEAP", 50.0)
    _anchor("CHEAP", 70.0)
    outcome = _verdict("CHEAP", "BUY")
    bp = generate_blueprint(outcome)
    assert bp is not None
    assert bp.status == TradeBlueprint.Status.RESTING
    assert float(bp.entry_price) < 50.51  # siempre bajo el cierre


def test_resting_does_not_consume_heat() -> None:
    """O-3: el heat ignora estrictamente las RESTING."""
    from apps.tactics.services.blueprint import heat_used

    _company("REST1")
    _prices("REST1", 42.51)
    _anchor("REST1", 50.0)
    outcome = _verdict("REST1", "SPECULATIVE_BUY")
    bp = generate_blueprint(outcome)
    assert bp is not None
    assert bp.status == TradeBlueprint.Status.RESTING
    assert heat_used() == Decimal("0.00")


def test_resting_does_not_consume_level_cap() -> None:
    """Dos RESTING del mismo nivel: cada sizing usa el cap completo."""
    _company("R2A")
    _prices("R2A", 42.51)
    _anchor("R2A", 50.0)
    _verdict("R2A", "SPECULATIVE_BUY")
    _company("R2B")
    _prices("R2B", 38.0)
    _anchor("R2B", 45.0)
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
    _anchor("FILL1", 50.0)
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
    _anchor("NOFIL", 50.0)
    outcome = _verdict("NOFIL", "SPECULATIVE_BUY")
    generate_blueprint(outcome)
    stats = check_resting_fills()
    assert stats["count"] == 0


def test_engine_dedups_one_blueprint_per_company() -> None:
    """O-4: TSM x2 outcomes → UNA póliza; gana el veredicto más fuerte."""
    _company("TSMO")
    _prices("TSMO", 42.51)
    _anchor("TSMO", 50.0)
    _verdict("TSMO", "SPECULATIVE_BUY")
    _verdict("TSMO", "SPECULATIVE_BUY")  # duplicado

    # presupuesto agotado simulado para no recorrer el mercado entero
    monkey_sweep = patch.object(sweep_tickers_module(), "_sweep_tickers", list)
    with monkey_sweep:
        stats = run_blueprint_engine()
    bps = TradeBlueprint.objects.filter(outcome__verdict__company__ticker="TSMO")
    assert bps.count() == 1  # dedup por empresa
    assert stats["resting"] + stats["generated"] >= 1
    assert "reposos" in str(stats) or stats["resting"] >= 1


def test_stale_hits_resting_too() -> None:
    """O-4: la tesis muerta mata también las órdenes de reposo."""
    _company("DEADR")
    _prices("DEADR", 42.51)
    _anchor("DEADR", 50.0)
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
    _anchor("STAT1", 50.0)
    _verdict("STAT1", "SPECULATIVE_BUY")
    stats = run_blueprint_engine()
    assert "resting" in stats
    assert stats["resting"] >= 1


def test_generate_aborts_when_price_at_or_above_fv() -> None:
    """Compuerta ontológica (Reapertura Táctica): precio ≥ FV = sin margen
    de seguridad = sin orden. El Tribunal jamás opera contra su ancla."""
    _company("MICRO")
    _prices("MICRO", 412.51)
    _anchor("MICRO", 1.0)  # FV 1.0 < precio 413 → la compuerta mata el ticket
    outcome = _verdict("MICRO", "SPECULATIVE_BUY")
    bp = generate_blueprint(outcome)
    assert bp is None
    from apps.tactics.services.blueprint import last_abort_reason

    reason = last_abort_reason("MICRO") or ""
    assert "sin margen de seguridad" in reason
    assert "≥ FV" in reason


def test_generate_aborts_when_dip_falls_below_zero() -> None:
    """Borde de microcap: ATR gigante vs precio nimio → el dip de 0.5xATR
    cae bajo cero → abort con nombre propio, jamás un LIMIT a $0.0000."""
    _company("MITE")
    _prices("MITE", 1.0)  # precio ~1.05, ATR ~0.5 → dip 0.25... forzamos ATR masivo
    _anchor("MITE", 2.0)
    outcome = _verdict("MITE", "SPECULATIVE_BUY")
    from unittest.mock import patch as _patch

    from apps.tactics.services import blueprint as _bp

    with _patch.object(_bp, "atr_svc", atr=_noop_atr):
        bp = generate_blueprint(outcome)
    assert bp is None
    from apps.tactics.services.blueprint import last_abort_reason

    reason = last_abort_reason("MITE") or ""
    assert "cae por debajo de cero" in reason


def _noop_atr(rows, period):
    """ATR masivo (5.0 > precio) para detonar el dip bajo cero."""
    from decimal import Decimal

    return Decimal("5.0")


def test_generate_aborts_when_margin_below_tp_ceiling() -> None:
    """Ley 3 intacta: margen < 2.5xATR → el TP técnico superaría el FV →
    abort con nombre propio (el sizing detona, no hay orden)."""
    _company("NIMIO")
    _prices("NIMIO", 42.51)
    _anchor("NIMIO", 45.0)  # margen ~2 < 2.5xATR ~5 → TP = 48 > FV 45
    outcome = _verdict("NIMIO", "SPECULATIVE_BUY")
    bp = generate_blueprint(outcome)
    assert bp is None
    from apps.tactics.services.blueprint import last_abort_reason

    assert "falta de margen de seguridad" in (last_abort_reason("NIMIO") or "")


def test_resting_choice_in_migration() -> None:
    assert TradeBlueprint.Status.RESTING == "RESTING"
    assert "RESTING" in [c[0] for c in TradeBlueprint.Status.choices]


def test_polizas_view_shows_resting(admin_client: Client, monkeypatch) -> None:
    _company("UIREST")
    _prices("UIREST", 42.51)
    _anchor("UIREST", 50.0)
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


def test_generate_aborts_below_price_floor() -> None:
    """Piso de precio (auditoría 2026-09-09): sub-$1 = penny stock —
    ticks de centavo, spreads anchos, stop OCO con derrame. La doctrina
    de valor profundo no opera ahí, y el aborto va ANTES de ATR/ancla."""
    _company("PENNY")
    _prices("PENNY", 0.42)  # close = 0.67 < 1.00
    _anchor("PENNY", 5.0)  # margen de sobra: el piso es lo que mata
    _outcome = _verdict("PENNY", "SPECULATIVE_BUY")
    assert generate_blueprint(_outcome) is None
    from apps.tactics.services.blueprint import last_abort_reason

    assert "penny stock" in (last_abort_reason("PENNY") or "")


def test_price_floor_exactly_at_one_dollar_passes() -> None:
    """Borde del piso INCLUSIVO a $1.00: promover solo sub-cent y jamás
    bloquear microcap saneada. close = 1.25 pasa y queda en reposo."""
    from unittest.mock import patch as _patch

    from apps.tactics.services import blueprint as _bp

    _company("DOI")
    _prices("DOI", 1.0)  # close = 1.25 ≥ 1.00
    _anchor("DOI", 4.0)
    _outcome = _verdict("DOI", "SPECULATIVE_BUY")
    with _patch.object(_bp, "atr_svc", atr=lambda rows, period: Decimal("0.05")):
        bp = generate_blueprint(_outcome)
    assert bp is not None
    assert bp.status == TradeBlueprint.Status.RESTING


def test_add_dca_aggregate_cap_aborts() -> None:
    """Cap agregado por empresa (auditoría 2026-09-09): cada blueprint
    respeta su cap de nivel, pero la SUMA por tesis también. Committed
    previo + nueva dosis > cap nivel x 1.5 → abort, antes del Juez."""

    _company("DOBLE")
    _prices("DOBLE", 42.51)
    _anchor("DOBLE", 60.0)
    prev_outcome = _verdict("DOBLE", "SPECULATIVE_BUY")
    assert generate_blueprint(prev_outcome) is not None
    prev_pk = TradeBlueprint.objects.get(outcome__verdict__company__ticker="DOBLE").pk
    TradeBlueprint.objects.filter(pk=prev_pk).update(position_value=Decimal("2000.00"))
    fresh_outcome = _verdict("DOBLE", "BUY")
    assert generate_blueprint(fresh_outcome) is None
    from apps.tactics.services.blueprint import last_abort_reason

    reason = last_abort_reason("DOBLE") or ""
    assert "cap agregado" in reason
