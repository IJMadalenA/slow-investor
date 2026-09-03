"""Suite E2E de integración (Fase V): Datos → Tribunal → Táctica.

Cruza las tres capas con mocks SOLO en las fronteras de red/LLM
(fair_value_fn; el veredicto entra por la vía real record_verdict). Todo lo
demás es el sistema de verdad: VerdictOutcome, backtest causal, motor táctico
(lock, sizing, heat, OCO).

Eficiencia de tabla y pureza causal: los abortos NO crean fila — dejan
SystemEvent documental; no existen estados inventados como ABORTED_BY_RISK.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from django.test.utils import override_settings

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.fundamentals.models import ValuationFact
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.supply_chain.services.outcomes import ensure_outcome_for_verdict
from apps.supply_chain.services.tribunal import TribunalResult
from apps.supply_chain.services.verdict_store import record_verdict
from apps.tactics.models import TradeBlueprint
from apps.tactics.services import blueprint as mod

D = Decimal


# --- fixtures de la cadena ----------------------------------------------------


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="E2EA", sic="3571", name="E2E Corp")


def _make_verdict(company: Company, verdict: str) -> TribunalVerdict:
    record_verdict(
        TribunalResult(
            ticker=company.ticker,
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict=verdict,
            rationale="sentencia E2E",
            model="test-model",
        ),
        source="hunt",
    )
    return TribunalVerdict.objects.get(company=company)


@pytest.fixture
def prices(company: Company) -> None:
    """16 velas ascendentes: entrada (último cierre) y ATR definidos."""
    for i in range(16):
        base = 90.0 + i
        DailyPrice.objects.create(
            company=company,
            trade_date=f"2026-08-{10 + i:02d}",
            open=base,
            high=base + 2.0,
            low=base - 1.0,
            close=base + 1.0,
            volume=1000,
        )


@pytest.fixture
def nominal_equity(settings):
    settings.TACTICAL_NOMINAL_EQUITY = 100_000


# --- Escenario A: el Golden Path ----------------------------------------------


@pytest.mark.django_db
@override_settings(TACTICAL_NOMINAL_EQUITY=100_000)
def test_e2e_golden_path_generates_blueprint(company: Company, prices, monkeypatch) -> None:
    """Datos excelentes + STRONG_BUY + gran descuento → póliza GENERATED con OCO."""
    monkeypatch.setattr(mod, "fair_value_fn", lambda _t: {"fair_price": D("200.00")})
    verdict = _make_verdict(company, "STRONG_BUY")
    ensure_outcome_for_verdict(verdict)

    stats = mod.run_blueprint_engine()

    assert stats["generated"] == 1
    bp = TradeBlueprint.objects.get()
    assert bp.status == TradeBlueprint.Status.GENERATED
    assert bp.sl_price < bp.entry_price < bp.tp_price
    # El TP jamás supera el fair value (Cruce Teleológico).
    assert bp.tp_price <= D("200.00")
    assert bp.shares > 0
    assert bp.capital_at_risk > 0
    oco = bp.oco_spec
    assert set(oco) == {"entry_leg", "stop_leg", "limit_leg"}
    assert oco["entry_leg"]["tif"] == "DAY"
    assert oco["stop_leg"]["tif"] == "GTC"
    assert oco["limit_leg"]["tif"] == "GTC"


@pytest.mark.django_db
@override_settings(TACTICAL_NOMINAL_EQUITY=100_000)
def test_e2e_golden_path_is_idempotent(company: Company, prices, monkeypatch) -> None:
    """Re-ejecución del motor: misma póliza, cero duplicados, cero abortos nuevos."""
    monkeypatch.setattr(mod, "fair_value_fn", lambda _t: {"fair_price": D("200.00")})
    verdict = _make_verdict(company, "STRONG_BUY")
    ensure_outcome_for_verdict(verdict)
    mod.run_blueprint_engine()
    first = TradeBlueprint.objects.get()

    stats2 = mod.run_blueprint_engine()

    assert stats2["generated"] == 0
    assert TradeBlueprint.objects.count() == 1
    assert TradeBlueprint.objects.get().pk == first.pk
    assert (
        SystemEvent.objects.filter(
            kind=SystemEvent.Kind.TACTICS, dedup_key__contains=":ABORT:"
        ).count()
        == 0
    )


# --- Escenario B: la trampa de valor ------------------------------------------


@pytest.mark.django_db
def test_e2e_value_trap_becomes_resting_order_at_value(
    company: Company, prices, monkeypatch, nominal_equity
) -> None:
    """Fase O: BUY con precio (106) sobre el ancla (50) → LIMIT de REPOSO.

    La Ley 3 se satisface por construccion bajando el entry al valor:
    la poliza nace RESTING (intencion, sin heat) esperando al ancla.
    """
    monkeypatch.setattr(mod, "fair_value_fn", lambda _t: {"fair_price": D("50.00")})
    verdict = _make_verdict(company, "BUY")
    ensure_outcome_for_verdict(verdict)

    stats = mod.run_blueprint_engine()

    assert stats["generated"] == 0
    assert stats["resting"] == 1
    assert stats["aborted"] == 0
    bp = TradeBlueprint.objects.get()
    assert bp.status == TradeBlueprint.Status.RESTING
    assert bp.limit_price < D("50.00")  # el LIMIT espera bajo el ancla
    assert bp.tp_price <= D("50.00")  # invariante Ley 3 por construccion
    # sin aborto: el value trap ya no mata, convierte
    assert not SystemEvent.objects.filter(
        kind=SystemEvent.Kind.TACTICS, dedup_key__contains=":ABORT:"
    ).exists()
    assert mod.last_abort_reason(company.ticker) is None


# --- Escenario C: la obsolescencia epistemológica ------------------------------


@pytest.mark.django_db
def test_e2e_obsolete_anchor_aborts(company: Company, prices) -> None:
    """BUY + descuento, pero el ancla tiene >540 días: aborto 'sin ancla fundamental'.

    Usa el fair_value REAL (sin mock): la doctrina C-2 trata el ancla vieja
    como ausente y el motor aborta su ticket como cualquier ausencia.
    """
    ValuationFact.objects.create(
        company=company,
        period_end=date(2024, 1, 1),  # >540 días de antigüedad
        model_used="graham",
        fair_value=D("300.00"),
        eps_diluted=D("5.00"),
        tangible_book_value=D("1_000_000"),
    )
    verdict = _make_verdict(company, "BUY")
    ensure_outcome_for_verdict(verdict)

    stats = mod.run_blueprint_engine()

    assert stats["generated"] == 0
    assert stats["aborted"] == 1
    assert TradeBlueprint.objects.count() == 0
    event = SystemEvent.objects.filter(
        kind=SystemEvent.Kind.TACTICS, dedup_key__contains=":ABORT:"
    ).get()
    assert "sin ancla fundamental" in event.message


# --- Escenario D: el rechazo del Tribunal --------------------------------------


@pytest.mark.django_db
def test_e2e_toxic_verdict_ignored_by_engine(company: Company, prices, monkeypatch) -> None:
    """TOXIC con ancla generosa: el motor táctico lo ignora por completo.

    Matiz doctrinal (corregido en Fase V): el veredicto TOXIC nace VIGENTE —
    INVALIDADA es exclusivo de la corrupción de premisas del negocio. El
    motor simplemente no lo procesa (fuera de BUY_LEVELS): cero blueprints y
    cero eventos de aborto.
    """
    monkeypatch.setattr(mod, "fair_value_fn", lambda _t: {"fair_price": D("200.00")})
    verdict = _make_verdict(company, "TOXIC")
    outcome = ensure_outcome_for_verdict(verdict)
    assert outcome.thesis_state == VerdictOutcome.ThesisState.VIGENTE

    stats = mod.run_blueprint_engine()

    assert stats["generated"] == 0
    assert stats["aborted"] == 0
    assert TradeBlueprint.objects.count() == 0
    assert SystemEvent.objects.filter(kind=SystemEvent.Kind.TACTICS).count() == 0
