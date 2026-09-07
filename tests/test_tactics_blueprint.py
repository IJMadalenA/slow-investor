"""Tests del motor de ejecución táctica (Fase 58): orquestador de blueprints."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.test.utils import override_settings

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.supply_chain.services.tribunal import TribunalResult
from apps.supply_chain.services.verdict_store import record_verdict
from apps.tactics.models import TradeBlueprint
from apps.tactics.services import blueprint as mod
from apps.tactics.services import sizing as sizing_svc

D = Decimal

# --- fixtures ---------------------------------------------------------------


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="TACT", sic="3571")


@pytest.fixture
def outcome(company: Company) -> VerdictOutcome:
    record_verdict(
        TribunalResult(
            ticker="TACT",
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="BUY",
            rationale="sentencia",
            model="test-model",
        ),
        source="hunt",
    )
    verdict = TribunalVerdict.objects.get(company=company)
    return VerdictOutcome.objects.create(verdict=verdict, thesis_state="VIGENTE")


@pytest.fixture
def prices(company: Company) -> None:
    """16 velas ascendentes con cierre final 100.00: ATR y entrada definidos."""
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
def fair_value_ok(monkeypatch):
    """Ancla fundamental estable: fair_price 120.00 (techo por encima del TP)."""
    monkeypatch.setattr(mod, "fair_value_fn", lambda ticker: {"fair_price": 120.0, "warnings": []})


@pytest.fixture(autouse=True)
def nominal_equity(settings):
    settings.TACTICAL_NOMINAL_EQUITY = 10000


# --- equity base ------------------------------------------------------------


@pytest.mark.django_db
def test_equity_nominal_is_primary(db) -> None:
    """Fase 73: el capital real (nominal) manda — la cartera registrada solo
    refleja posiciones, jamás el cash de la cuenta."""
    equity, source = mod.equity_base()
    assert equity == D("10000.00")
    assert source == "nominal"


@pytest.mark.django_db
def test_equity_without_any_base_is_zero(db) -> None:
    with override_settings(TACTICAL_NOMINAL_EQUITY=0):
        equity, source = mod.equity_base()
    assert equity == D("0")
    assert source == "ninguna"


@pytest.mark.django_db
def test_equity_cartera_only_without_nominal(company: Company, prices) -> None:
    """Sin nominal, la cartera activa valorada a cierre es el fallback."""
    from apps.portfolio.models import Position

    Position.objects.create(
        company=company,
        average_buy_price=D("50.0000"),
        shares=D("10.0000"),
        entry_date="2026-08-25",
    )
    with override_settings(TACTICAL_NOMINAL_EQUITY=0):
        equity, source = mod.equity_base()
    assert source == "cartera"
    assert equity == D("1060.00")  # 10 x 106.00 (último cierre)


# --- heat -------------------------------------------------------------------


@pytest.mark.django_db
def test_heat_sums_live_blueprints_only(company: Company, outcome: VerdictOutcome) -> None:
    TradeBlueprint.objects.create(
        outcome=outcome,
        atr_value=D("2.5000"),
        atr_period=14,
        atr_multiple=D("2.00"),
        entry_price=D("100.0000"),
        fair_value_price=D("120.0000"),
        equity_value=D("10000.00"),
        risk_pct=D("1.00"),
        sl_price=D("95.0000"),
        stop_distance=D("5.0000"),
        tp_price=D("107.5000"),
        shares=5,
        capital_at_risk=D("25.00"),
        position_value=D("500.00"),
        limit_price=D("100.0000"),
        oco_spec={},
    )
    assert mod.heat_used() == D("25.00")
    TradeBlueprint.objects.update(order_status=TradeBlueprint.OrderStatus.CANCELLED)
    assert mod.heat_used() == D("0")


# --- generación -------------------------------------------------------------


@pytest.mark.django_db
def test_happy_path_creates_resting_blueprint(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    """Reapertura Táctica: la entrada nace SIEMPRE en reposo — LIMIT una
    pizca bajo el mercado (precio - 0.5xATR) esperando el dip. El GENERATED
    (compra a mercado) desapareció: jamás se persigue precio."""
    bp = mod.generate_blueprint(outcome)
    assert bp is not None
    assert bp.status == TradeBlueprint.Status.RESTING
    # close 106, ATR ~3 → entry = 106 - 1.5 = 104.5 (el dip de 0.5xATR)
    assert bp.entry_price == D("104.5000")
    assert bp.shares >= 1
    assert bp.sl_price < bp.entry_price
    assert bp.tp_price <= bp.fair_value_price
    assert bp.tp_price >= bp.entry_price
    assert bp.entry_tif == "GTC"
    assert bp.oco_tif == "GTC"
    assert bp.oco_spec["stop_leg"]["tif"] == "GTC"
    assert bp.oco_spec["limit_leg"]["tif"] == "GTC"
    assert bp.oco_spec["stop_leg"]["stop_price"] == str(bp.sl_price)
    assert "TACT" in str(bp)
    assert str(bp.shares) in str(bp)
    assert SystemEvent.objects.filter(
        kind="tactics", dedup_key__startswith="TACTICS:TACT:RESTING"
    ).exists()


@pytest.mark.django_db
def test_generation_is_idempotent_by_dedup(outcome: VerdictOutcome, prices, fair_value_ok) -> None:
    mod.generate_blueprint(outcome)
    mod.generate_blueprint(outcome)
    assert SystemEvent.objects.filter(kind="tactics", dedup_key__contains="RESTING").count() == 1


@pytest.mark.django_db
def test_abort_without_fair_value_records_event(
    company: Company, outcome: VerdictOutcome, prices
) -> None:
    """Doctrina: sin ancla fundamental no hay fila, solo un evento de aborto."""
    bp = mod.generate_blueprint(outcome)
    assert bp is None
    assert not TradeBlueprint.objects.exists()
    abort_event = SystemEvent.objects.filter(kind="tactics", dedup_key__contains="ABORT").first()
    assert abort_event is not None
    assert "sin ancla fundamental" in abort_event.message


@pytest.mark.django_db
def test_abort_without_prices(company: Company, outcome: VerdictOutcome, fair_value_ok) -> None:
    assert mod.generate_blueprint(outcome) is None
    assert not TradeBlueprint.objects.exists()


@pytest.mark.django_db
def test_engine_skips_existing_and_marks_stale(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    bp = mod.generate_blueprint(outcome)
    assert bp is not None
    result = mod.run_blueprint_engine()
    assert result["generated"] == 0
    assert result["skipped"] == 1
    # la tesis muere → el blueprint se marca STALE, la póliza no se negocia
    outcome.thesis_state = VerdictOutcome.ThesisState.INVALIDADA
    outcome.save(update_fields=["thesis_state"])
    result = mod.run_blueprint_engine()
    bp.refresh_from_db()
    assert bp.status == TradeBlueprint.Status.STALE
    assert result["stale"] == 1


@pytest.mark.django_db
def test_heat_block_aborts_new_generation(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    bp = mod.generate_blueprint(outcome)
    assert bp is not None
    # Reapertura Táctica: la entrada nace RESTING (no consume heat). Para
    # llenar el calor simulamos la TRANSICIÓN REAL del sistema — el mercado
    # cruzó el LIMIT (check_resting_fills) → GENERATED → el riesgo ya vive.
    bp.status = TradeBlueprint.Status.GENERATED
    bp.save(update_fields=["status", "updated_at"])
    # llenar el calor hasta el techo con un segundo blueprint (otra empresa)
    other = Company.objects.create(ticker="HOTX", sic="3571")
    record_verdict(
        TribunalResult(
            ticker="HOTX",
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="BUY",
            rationale="r",
            model="m",
        ),
        source="hunt",
    )
    verdict = TribunalVerdict.objects.get(company=other)
    out2 = VerdictOutcome.objects.create(verdict=verdict, thesis_state="VIGENTE")
    for i in range(16):
        base = 90.0 + i
        DailyPrice.objects.create(
            company=other,
            trade_date=f"2026-08-{10 + i:02d}",
            open=base,
            high=base + 2.0,
            low=base - 1.0,
            close=base + 1.0,
            volume=1000,
        )
    with override_settings(TACTICAL_NOMINAL_EQUITY=100):
        # heat restante: 10000*6% ya consumido por el primer blueprint (riesgo alto
        # relativo a un equity de 100) → aborto por calor
        assert mod.generate_blueprint(out2) is None
        assert (
            SystemEvent.objects.filter(kind="tactics", dedup_key__contains="ABORT")
            .filter(message__contains="calor de cartera")
            .exists()
        )


@pytest.mark.django_db
def test_engine_queries_bounded(
    company: Company,
    outcome: VerdictOutcome,
    prices,
    fair_value_ok,
    django_assert_max_num_queries,
) -> None:
    """Una corrida para 1 empresa mantiene las queries acotadas (sin N+1 por campo)."""
    with django_assert_max_num_queries(40):
        mod.run_blueprint_engine()


@pytest.mark.django_db
def test_abort_without_enough_prices_for_atr(
    company: Company, outcome: VerdictOutcome, fair_value_ok
) -> None:
    """Menos de period+1 velas: sin ATR no hay aproximación ni operación."""
    for i in range(10):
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
    assert mod.generate_blueprint(outcome) is None
    assert (
        SystemEvent.objects.filter(kind="tactics", dedup_key__contains="ABORT")
        .filter(message__contains="sin ATR")
        .exists()
    )


@pytest.mark.django_db
def test_abort_without_equity_base(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    with override_settings(TACTICAL_NOMINAL_EQUITY=0):
        assert mod.generate_blueprint(outcome) is None
    assert (
        SystemEvent.objects.filter(kind="tactics", dedup_key__contains="ABORT")
        .filter(message__contains="sin equity base")
        .exists()
    )


@pytest.mark.django_db
def test_event_dedup_race_guard(outcome: VerdictOutcome) -> None:
    """La constraint UNIQUE es la última palabra: re-intento idéntico no duplica."""
    parts = {"ticker": "TACT"}
    mod._record_event("ABORT", outcome.verdict.company, "motivo", parts)
    mod._record_event("ABORT", outcome.verdict.company, "motivo", parts)
    assert SystemEvent.objects.filter(kind="tactics").count() == 1


@pytest.mark.django_db
def test_engine_counts_resting(
    company: Company, outcome: VerdictOutcome, prices, monkeypatch
) -> None:
    """Reapertura Táctica: ancla sobre el mercado → la póliza nace RESTING
    (LIMIT = precio - 0.5xATR), jamás GENERATED ni abortada por margen."""
    monkeypatch.setattr(mod, "fair_value_fn", lambda _t: {"fair_price": D("150.00")})
    result = mod.run_blueprint_engine()
    assert result["resting"] == 1
    assert result["generated"] == 0
    assert result["aborted"] == 0


# --- remediación review F58 -------------------------------------------------


@pytest.mark.django_db
def test_stale_blueprint_blocks_regeneration_without_crash(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    """Póliza STALE + tesis de vuelta a VIGENTE: skip idempotente, sin crash.

    El OneToOne es inquebrantable; una póliza muerta no se renegocia (si el
    operador quiere una nueva, borra la fila: decisión humana, no automática).
    """
    assert mod.generate_blueprint(outcome) is not None
    outcome.thesis_state = VerdictOutcome.ThesisState.INVALIDADA
    outcome.save(update_fields=["thesis_state"])
    assert mod.run_blueprint_engine()["stale"] == 1
    # la tesis "revive" (vía DB directa o cambio futuro de doctrina)
    outcome.thesis_state = VerdictOutcome.ThesisState.VIGENTE
    outcome.save(update_fields=["thesis_state"])
    result = mod.run_blueprint_engine()  # no debe lanzar IntegrityError
    assert result["skipped"] == 1
    assert result["generated"] == 0
    assert TradeBlueprint.objects.count() == 1


@pytest.mark.django_db
def test_outcome_deletion_protected_by_blueprint(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    """PROTECT: no se borra un outcome con póliza viva (historia auditable)."""
    from django.db.models import ProtectedError

    assert mod.generate_blueprint(outcome) is not None
    with pytest.raises(ProtectedError):
        outcome.delete()


@pytest.mark.django_db
def test_generated_event_records_cap_warnings(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    """Sin statements, el halving/warning del cap queda rastro en el evento."""
    mod.generate_blueprint(outcome)
    event = SystemEvent.objects.filter(kind="tactics", dedup_key__contains="RESTING").first()
    assert event is not None
    assert "scoring indisponible" in event.message


@pytest.mark.django_db
def test_events_carry_company_fk(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    """El ledger muestra el ticker en el admin (FK company poblada)."""
    mod.generate_blueprint(outcome)
    event = SystemEvent.objects.filter(kind="tactics").first()
    assert event is not None
    assert event.company is not None
    assert event.company.ticker == "TACT"


# --- carrera de heat (Fase A, hallazgo A-2) ----------------------------------


def _race_outcome(ticker: str) -> tuple[Company, VerdictOutcome]:
    """Segundo outcome independiente para forzar dos generaciones en paralelo."""
    other = Company.objects.create(ticker=ticker, sic="3571")
    record_verdict(
        TribunalResult(
            ticker=ticker,
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="BUY",
            rationale="sentencia",
            model="test-model",
        ),
        source="hunt",
    )
    verdict = TribunalVerdict.objects.get(company=other)
    outcome2 = VerdictOutcome.objects.create(verdict=verdict, thesis_state="VIGENTE")
    return other, outcome2


def _race_prices(other: Company) -> None:
    for i in range(16):
        base = 90.0 + i
        DailyPrice.objects.create(
            company=other,
            trade_date=f"2026-08-{10 + i:02d}",
            open=base,
            high=base + 2.0,
            low=base - 1.0,
            close=base + 1.0,
            volume=1000,
        )


@pytest.mark.django_db(transaction=True)
def test_concurrent_generation_respects_heat_ceiling(
    company: Company,
    outcome: VerdictOutcome,
    prices,
    fair_value_ok,
    monkeypatch,
) -> None:
    """Carrera A-2: dos generaciones simultáneas de outcomes distintos.

    Cada póliza pretende el 4% del equity (riesgo 400 de 10000); el techo de
    calor es 6% (600). Ambos threads leen heat=0 sincronizados por barrera:
    sin lock, ambas pólizas se crean a tamaño completo (800 > 600 → TECHO
    VIOLADO). Con select_for_update + recálculo bajo lock, la segunda se
    re-dimensiona o aborta y el calor total jamás supera el techo.
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connections

    monkeypatch.setattr(
        sizing_svc, "dynamic_risk_pct", lambda *a, **k: D("4.00")
    )  # dosis sobredimensionada: el vector es el heat (call-site vía módulo)
    # El vector bajo prueba es el heat de cartera, no el peso del nivel: se
    # neutraliza el cap (80% del equity en valor de posición) para que el
    # tamaño lo dicte el riesgo (66 acciones x 6 de stop = ~396) y la carrera
    # pueda violar el techo de 600. Sin esto, cualquier cap de posición razona-
    # ble clipea las acciones y el riesgo por póliza queda muy por debajo.
    monkeypatch.setattr(mod, "level_cap_pct", lambda verdict, company: (D("80.00"), []))
    other_company, other_outcome = _race_outcome("TACT2")
    _race_prices(other_company)
    fv_map = {
        "TACT": {"fair_price": 120.0, "warnings": []},
        "TACT2": {"fair_price": 120.0, "warnings": []},
    }
    monkeypatch.setattr(mod, "fair_value_fn", lambda ticker: fv_map[ticker])

    barrier = threading.Barrier(2, timeout=10)
    real_heat = mod.heat_used

    def racing_heat() -> D:
        import contextlib

        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait()  # en verde, el 2º hilo llega tarde y rompe la barrera
        return real_heat()

    monkeypatch.setattr(mod, "heat_used", racing_heat)

    def run(target: VerdictOutcome) -> mod.TradeBlueprint | None:
        try:
            return mod.generate_blueprint(target)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, [outcome, other_outcome]))

    heat_max = D("10000.00") * D("6.00") / D("100")  # techo: 600
    total_heat = real_heat()
    assert total_heat <= heat_max, (
        f"TECHO DE CALOR VIOLADO: {total_heat} > {heat_max} "
        f"({TradeBlueprint.objects.count()} blueprints)"
    )
    assert any(r is not None for r in results)  # al menos una póliza existe


# --- Fase D (D-1): máquina de estados del order_status -----------------------


@pytest.mark.django_db
def test_order_status_legal_transitions_accepted(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:

    bp = mod.generate_blueprint(outcome)
    assert bp is not None
    bp.order_status = TradeBlueprint.OrderStatus.PLACED
    bp.full_clean(exclude=None)  # type: ignore[call-arg]
    bp.save()
    bp.order_status = TradeBlueprint.OrderStatus.FILLED
    bp.full_clean(exclude=None)  # type: ignore[call-arg]
    bp.save()


@pytest.mark.django_db
def test_order_status_terminal_states_are_frozen(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    from django.core.exceptions import ValidationError

    bp = mod.generate_blueprint(outcome)
    assert bp is not None
    bp.order_status = TradeBlueprint.OrderStatus.FILLED
    bp.save()
    for forbidden in ("PLACED", "CANCELLED", "REJECTED"):
        bp.order_status = forbidden
        with pytest.raises(ValidationError):
            bp.full_clean(exclude=None)  # type: ignore[call-arg]


@pytest.mark.django_db
def test_stale_blueprint_order_status_is_frozen(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    from django.core.exceptions import ValidationError

    bp = mod.generate_blueprint(outcome)
    assert bp is not None
    bp.status = TradeBlueprint.Status.STALE
    bp.save()
    bp.order_status = TradeBlueprint.OrderStatus.PLACED
    with pytest.raises(ValidationError):
        bp.full_clean(exclude=None)  # type: ignore[call-arg]


@pytest.mark.django_db
def test_admin_order_status_change_is_audited(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok, admin_user, rf
) -> None:
    """D-1: la única decisión humana del sistema queda en el ledger."""
    from django import forms as django_forms
    from django.contrib import admin as django_admin

    from apps.tactics.admin import TradeBlueprintAdmin

    bp = mod.generate_blueprint(outcome)
    assert bp is not None
    request = rf.post("/admin/")
    request.user = admin_user
    model_admin = TradeBlueprintAdmin(TradeBlueprint, django_admin.site)

    bp.order_status = TradeBlueprint.OrderStatus.PLACED
    model_admin.save_model(request, bp, form=django_forms.Form(), change=True)

    event = SystemEvent.objects.filter(kind=SystemEvent.Kind.TACTICS, payload__to="PLACED").latest(
        "created_at"
    )
    assert "order_status" in event.message
    assert event.payload["from"] is None
    assert event.payload["to"] == "PLACED"


@pytest.mark.django_db
def test_stored_atr_reproduces_sl_exactly(
    company: Company, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    """D-3 (propiedad de auditoría F59): recomputar el SL desde la FILA
    almacenada reproduce el SL persistido — lo usado = lo auditado."""
    from decimal import ROUND_DOWN

    bp = mod.generate_blueprint(outcome)
    assert bp is not None
    recomputed = (bp.entry_price - bp.atr_multiple * bp.atr_value).quantize(
        Decimal("0.0001"), rounding=ROUND_DOWN
    )
    assert bp.sl_price == recomputed
