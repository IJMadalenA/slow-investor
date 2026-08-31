"""Tests del backtest causal (Fase 57, Bloque A): epistemología del veredicto."""

from __future__ import annotations

import contextlib
import json
from datetime import date, timedelta

import pytest
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone as dj_timezone

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.supply_chain.models import ThesisTransition, TribunalVerdict, VerdictOutcome
from apps.supply_chain.services.causal import (
    causal_text,
    deterioration,
    premise_snapshot,
    run_causal_backtest,
)

# --- fixtures ---------------------------------------------------------------


def _company(ticker: str = "CAUS") -> Company:
    return Company.objects.create(ticker=ticker)


def _verdict(company: Company, verdict: str = "BUY", days_ago: int = 300) -> TribunalVerdict:
    row = TribunalVerdict.objects.create(
        company=company,
        source="hunt",
        verdict=verdict,
        rationale="sentencia",
        model="deepseek/deepseek-v4-flash",
    )
    TribunalVerdict.objects.filter(pk=row.pk).update(
        created_at=dj_timezone.now() - timedelta(days=days_ago)
    )
    row.refresh_from_db()
    return row


def _statement(company: Company, kind: str, period_end: date, data: dict) -> None:
    from apps.fundamentals.models import Statement

    Statement.objects.create(
        company=company,
        statement_type=kind,
        period_end=period_end,
        fiscal_period="FY",
        data=data,
    )


def _statements(
    company: Company,
    *,
    period_end: date,
    revenue: float,
    gross: float,
    liabilities: float,
    equity: float,
    inventory: float | None = None,
) -> None:
    _statement(
        company,
        "income",
        period_end,
        {"total_revenue": revenue, "total_gross_profit": gross, "net_income": revenue * 0.1},
    )
    balance: dict = {
        "total_assets": equity * 2,
        "total_liabilities": liabilities,
        "total_equity": equity,
    }
    if inventory is not None:
        balance["net_inventory"] = inventory
    _statement(company, "balance", period_end, balance)


def _outcome(
    verdict: TribunalVerdict,
    *,
    status: str = "MATURED",
    alpha_pct: float | None = None,
    premise: dict | None = None,
) -> VerdictOutcome:
    return VerdictOutcome.objects.create(
        verdict=verdict,
        status=status,
        alpha_pct=alpha_pct,
        premise_snapshot=premise,
    )


def _anchor(monkeypatch, upside: float) -> None:
    from apps.market.services import fair_value as fv

    monkeypatch.setattr(
        fv,
        "fair_value",
        lambda ticker: {
            "ticker": ticker,
            "price": 10.0,
            "fair_price": round(10.0 * (1 + upside / 100), 4),
            "upside_pct": upside,
            "anchors": {},
            "vs_sector": {},
            "warnings": [],
        },
    )


def _premise(
    *,
    gm: float | None = 0.40,
    de: float | None = 0.5,
    growth: float | None = 0.10,
    inventory: float | None = None,
) -> dict:
    return {
        "as_of": "2025-01-01",
        "gross_margin": gm,
        "debt_to_equity": de,
        "revenue_growth": growth,
        "net_inventory": inventory,
    }


# --- premise_snapshot -------------------------------------------------------


@pytest.mark.django_db
def test_premise_snapshot_retroactive() -> None:
    """El snapshot del día del veredicto usa SOLO statements previos a la fecha."""
    company = _company()
    _statements(
        company,
        period_end=date(2023, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_100.0,
        gross=440.0,
        liabilities=550.0,
        equity=1_100.0,
    )
    snapshot = premise_snapshot(company.id, date(2025, 6, 1))
    assert snapshot is not None
    assert snapshot["as_of"] == "2025-06-01"
    assert snapshot["gross_margin"] == pytest.approx(0.40)
    assert snapshot["debt_to_equity"] == pytest.approx(0.5)
    assert snapshot["revenue_growth"] == pytest.approx(0.10)


@pytest.mark.django_db
def test_premise_snapshot_none_without_statements() -> None:
    company = _company()
    assert premise_snapshot(company.id, date(2026, 1, 1)) is None


@pytest.mark.django_db
def test_premise_snapshot_after_verdict_excludes_future() -> None:
    """Statements posteriores a as_of jamás contaminan el snapshot."""
    company = _company()
    _statements(
        company,
        period_end=date(2026, 12, 31),
        revenue=1_000.0,
        gross=100.0,
        liabilities=5_000.0,
        equity=100.0,
    )
    assert premise_snapshot(company.id, date(2026, 1, 1)) is None


# --- deterioration (reglas firmadas) ---------------------------------------


def test_deterioration_margin_drop() -> None:
    violations = deterioration(_premise(gm=0.40), _premise(gm=0.36))
    assert any("margen bruto" in v for v in violations)


def test_deterioration_debt_increase() -> None:
    assert any("D/E" in v for v in deterioration(_premise(de=0.5), _premise(de=1.05)))


def test_deterioration_debt_red_line() -> None:
    assert any("línea roja" in v for v in deterioration(_premise(de=1.0), _premise(de=1.6)))


def test_deterioration_revenue_contraction() -> None:
    violations = deterioration(_premise(), _premise(growth=-0.06))
    assert any("ingresos" in v for v in violations)


def test_deterioration_inventory_jump() -> None:
    violations = deterioration(_premise(inventory=100.0), _premise(inventory=145.0))
    assert any("inventario" in v for v in violations)


def test_deterioration_intact_premises() -> None:
    assert deterioration(_premise(inventory=100.0), _premise(inventory=110.0)) == []


def test_deterioration_missing_data_never_penalizes() -> None:
    """Sin dato para una regla, la regla se salta: ausencia no es corrupción."""
    before = _premise(gm=None, de=None, growth=None, inventory=None)
    after = _premise(gm=None, de=None, growth=None, inventory=None)
    assert deterioration(before, after) == []


# --- máquina de estados: BUY ------------------------------------------------


@pytest.mark.django_db
def test_buy_pending_intact_stays_vigente(monkeypatch) -> None:
    _anchor(monkeypatch, upside=30.0)
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=100)
    _outcome(verdict, status="PENDING", premise=_premise())
    result = run_causal_backtest()
    assert result["transitions"] == []
    outcome_row = VerdictOutcome.objects.first()
    assert outcome_row is not None
    assert outcome_row.thesis_state == "VIGENTE"


@pytest.mark.django_db
def test_buy_pending_born_above_anchor_stays_vigente(monkeypatch) -> None:
    """U-1: tesis que NACE sobre el ancla no ha cruzado nada → VIGENTE.

    El control del precio de entrada es de la capa táctica (margen de
    seguridad); la causal solo juzga convergencia al vencimiento del horizonte.
    """
    _anchor(monkeypatch, upside=-50.0)
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=10)
    _outcome(verdict, status="PENDING", premise=_premise())
    result = run_causal_backtest()
    assert result["transitions"] == []
    outcome_row = VerdictOutcome.objects.first()
    assert outcome_row is not None
    assert outcome_row.thesis_state == "VIGENTE"


@pytest.mark.django_db
def test_buy_matured_crosses_anchor_cumplida(monkeypatch) -> None:
    """CUMPLIDA: el precio cruza el fair_value — convergencia con el valor."""
    _anchor(monkeypatch, upside=-2.0)
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=300)
    _outcome(verdict, alpha_pct=1.0, premise=_premise())
    result = run_causal_backtest()
    assert len(result["transitions"]) == 1
    transition = result["transitions"][0]
    assert transition["to_state"] == "CUMPLIDA"
    outcome_row = VerdictOutcome.objects.first()
    assert outcome_row is not None
    assert outcome_row.thesis_state == "CUMPLIDA"
    assert ThesisTransition.objects.count() == 1
    assert SystemEvent.objects.filter(kind="thesis").count() == 1


@pytest.mark.django_db
def test_buy_matured_below_anchor_vencida(monkeypatch) -> None:
    _anchor(monkeypatch, upside=40.0)
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=300)
    _outcome(verdict, alpha_pct=-1.0, premise=_premise())
    result = run_causal_backtest()
    assert result["transitions"][0]["to_state"] == "VENCIDA"
    # upside 40% >= 25% → VENCIDA + asimetría salvaje: la propuesta SÍ se emite.
    assert len(result["proposals"]) == 1


@pytest.mark.django_db
def test_vencida_proposal_requires_wild_asymmetry(monkeypatch) -> None:
    """Prudencia: VENCIDA sin asimetría salvaje (< 25%) solo se registra."""
    _anchor(monkeypatch, upside=10.0)
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=300)
    _outcome(verdict, alpha_pct=-1.0, premise=_premise())
    result = run_causal_backtest()
    assert result["transitions"][0]["to_state"] == "VENCIDA"
    assert result["proposals"] == []
    assert SystemEvent.objects.filter(kind="proposal").count() == 0


@pytest.mark.django_db
def test_deterioration_invalidates_pending(monkeypatch) -> None:
    """INVALIDADA puede ocurrir antes del horizonte: la premisa muere primero."""
    _anchor(monkeypatch, upside=30.0)
    company = _company()
    # Premisa al veredicto: margen 40%. Hoy: 30% → caída de 10pp.
    _statements(
        company,
        period_end=date(2023, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    _statements(
        company,
        period_end=date(2025, 12, 31),
        revenue=1_000.0,
        gross=300.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=100)
    _outcome(verdict, status="PENDING", premise=_premise(gm=0.40))
    result = run_causal_backtest()
    assert result["transitions"][0]["to_state"] == "INVALIDADA"
    assert "margen bruto" in result["transitions"][0]["reason"]
    outcome_row = VerdictOutcome.objects.first()
    assert outcome_row is not None
    assert outcome_row.thesis_state == "INVALIDADA"


@pytest.mark.django_db
def test_cumplida_is_terminal(monkeypatch) -> None:
    _anchor(monkeypatch, upside=-2.0)
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=300)
    _outcome(verdict, alpha_pct=1.0, premise=_premise())
    run_causal_backtest()
    run_causal_backtest()  # segunda corrida: terminal, sin re-transición
    assert ThesisTransition.objects.count() == 1
    outcome_row = VerdictOutcome.objects.first()
    assert outcome_row is not None
    assert outcome_row.thesis_state == "CUMPLIDA"


@pytest.mark.django_db
def test_vencida_can_later_cumplida(monkeypatch) -> None:
    """VENCIDA → CUMPLIDA: el mercado reconoce el valor tarde, pero lo reconoce."""
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=300)
    outcome = _outcome(verdict, alpha_pct=-1.0, premise=_premise())
    outcome.thesis_state = "VENCIDA"
    outcome.save(update_fields=["thesis_state"])
    _anchor(monkeypatch, upside=-5.0)
    result = run_causal_backtest()
    assert result["transitions"][0]["to_state"] == "CUMPLIDA"
    assert ThesisTransition.objects.filter(from_state="VENCIDA", to_state="CUMPLIDA").exists()


# --- máquina de estados: SELL -----------------------------------------------


@pytest.mark.django_db
def test_sell_matured_alpha_negative_cumplida(monkeypatch) -> None:
    """SELL acertado: la sobrevaloración se purgó — tesis materializada."""
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "SELL", days_ago=300)
    _outcome(verdict, alpha_pct=-8.0, premise=_premise())
    result = run_causal_backtest()
    assert result["transitions"][0]["to_state"] == "CUMPLIDA"
    assert result["proposals"] == []  # SELL jamás genera propuesta de doblar


@pytest.mark.django_db
def test_sell_matured_alpha_positive_vencida(monkeypatch) -> None:
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "SELL", days_ago=300)
    _outcome(verdict, alpha_pct=12.0, premise=_premise())
    result = run_causal_backtest()
    assert result["transitions"][0]["to_state"] == "VENCIDA"


@pytest.mark.django_db
def test_sell_deterioration_confirms_never_invalidates(monkeypatch) -> None:
    """El negocio que se pudre CONFIRMA la tesis de venta: no la invalida."""
    company = _company()
    _statements(
        company,
        period_end=date(2023, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    _statements(
        company,
        period_end=date(2025, 12, 31),
        revenue=1_000.0,
        gross=100.0,
        liabilities=900.0,
        equity=100.0,
    )
    verdict = _verdict(company, "SELL", days_ago=300)
    _outcome(verdict, alpha_pct=-8.0, premise=_premise(gm=0.40))
    result = run_causal_backtest()
    assert result["transitions"][0]["to_state"] == "CUMPLIDA"


# --- auditoría y cadencia ---------------------------------------------------


@pytest.mark.django_db
def test_run_daily_scoring_includes_causal_block(monkeypatch) -> None:
    from apps.core.services import alerts
    from apps.supply_chain.services.outcomes import run_daily_scoring

    _anchor(monkeypatch, upside=-2.0)
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=300)
    _outcome(verdict, alpha_pct=1.0, premise=_premise())
    sent: list[str] = []
    monkeypatch.setattr(alerts, "send_telegram_alert", lambda text: sent.append(text) or True)
    result = run_daily_scoring(horizon_months=6)
    assert result["alerted"] is True
    assert "🧠 BACKTEST CAUSAL" in sent[0]
    assert "CUMPLIDA" in sent[0]
    assert result["causal"]["transitions"][0]["to_state"] == "CUMPLIDA"


@pytest.mark.django_db
def test_causal_text_empty_when_silent() -> None:
    assert causal_text({"transitions": [], "proposals": []}) == ""


@pytest.mark.django_db
def test_skip_outcome_without_statements(monkeypatch) -> None:
    """Sin statements ni en el veredicto ni hoy: la tesis queda como está."""
    _anchor(monkeypatch, upside=30.0)
    company = _company()
    verdict = _verdict(company, "BUY", days_ago=300)
    _outcome(verdict, alpha_pct=1.0)
    result = run_causal_backtest()
    assert result["transitions"] == []
    assert result["skipped_no_data"] == 1


@pytest.mark.django_db
def test_transitions_append_only(monkeypatch) -> None:
    """La historia no se reescribe: dos corridas solo añaden filas nuevas."""
    _anchor(monkeypatch, upside=-2.0)
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=300)
    _outcome(verdict, alpha_pct=1.0, premise=_premise())
    run_causal_backtest()
    run_causal_backtest()
    rows = list(ThesisTransition.objects.order_by("created_at"))
    assert len(rows) == 1
    assert rows[0].from_state == "VIGENTE"
    assert rows[0].to_state == "CUMPLIDA"


@pytest.mark.django_db
def test_causal_backtest_no_query_explosion(monkeypatch) -> None:
    """3 outcomes con 2 statements cada uno: queries acotadas (sin N+1 salvaje)."""
    from apps.fundamentals.models import Statement

    _anchor(monkeypatch, upside=-2.0)
    for i in range(3):
        company = _company(f"CAUS{i}")
        _statements(
            company,
            period_end=date(2024, 12, 31),
            revenue=1_000.0,
            gross=400.0,
            liabilities=500.0,
            equity=1_000.0,
        )
        verdict = _verdict(company, "BUY", days_ago=300)
        _outcome(verdict, alpha_pct=1.0, premise=_premise())
    assert Statement.objects.count() == 6
    from django.db import connection

    with CaptureQueriesContext(connection) as ctx:
        result = run_causal_backtest()
    assert len(result["transitions"]) == 3
    assert len(ctx) < 40


# --- endpoint de errores persiste en SystemEvent ----------------------------


@pytest.mark.django_db
def test_error_alert_endpoint_persists_system_event(monkeypatch) -> None:
    from apps.core.services import alerts as alerts_svc

    _company("CAUS")
    monkeypatch.setattr(alerts_svc, "send_telegram_alert", lambda text: True)
    response = Client().post(
        "/api/v1/alerts/error",
        data=json.dumps(
            {
                "workflow": "1 - Universe Ingestion",
                "node": "Ensure Data",
                "error": "timeout",
                "ticker": "CAUS",
            }
        ),
        content_type="application/json",
    )
    assert response.status_code == 200
    event = SystemEvent.objects.get(kind=SystemEvent.Kind.ERROR)
    assert event.company.ticker == "CAUS"
    assert "1 - Universe Ingestion" in event.message


# --- aristas para cobertura ---------------------------------------------------


def test_div_edge_cases() -> None:
    from apps.supply_chain.services.causal import _div

    assert _div(1, "x") is None
    assert _div("x", 1) is None
    assert _div(1, 0) is None
    assert _div(1, 4) == 0.25


def test_fair_upside_unknown_ticker(monkeypatch) -> None:
    from apps.market.services import fair_value as fv
    from apps.supply_chain.services.causal import fair_upside

    def boom(ticker: str) -> dict:
        raise ValueError(f"empresa no ingerida: {ticker}")

    monkeypatch.setattr(fv, "fair_value", boom)
    assert fair_upside("ZZZZ") is None


def test_fair_upside_without_anchor(monkeypatch) -> None:
    from apps.market.services import fair_value as fv
    from apps.supply_chain.services.causal import fair_upside

    monkeypatch.setattr(
        fv, "fair_value", lambda ticker: {"upside_pct": None, "warnings": ["sin anclas"]}
    )
    assert fair_upside("ZZZZ") is None


@pytest.mark.django_db
def test_sell_pending_stays_vigente() -> None:
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "SELL", days_ago=100)
    _outcome(verdict, status="PENDING", premise=_premise())
    result = run_causal_backtest()
    assert result["transitions"] == []
    outcome_row = VerdictOutcome.objects.first()
    assert outcome_row is not None
    assert outcome_row.thesis_state == "VIGENTE"


@pytest.mark.django_db
def test_no_retransition_to_same_state() -> None:
    """VENCIDA que se re-clasifica VENCIDA: sin fila nueva, sin evento."""
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "SELL", days_ago=300)
    outcome = _outcome(verdict, alpha_pct=12.0, premise=_premise())
    outcome.thesis_state = "VENCIDA"
    outcome.save(update_fields=["thesis_state"])
    result = run_causal_backtest()
    assert result["transitions"] == []
    assert ThesisTransition.objects.count() == 0


@pytest.mark.django_db
def test_premise_snapshot_backfilled_from_verdict_date(monkeypatch) -> None:
    """Snapshot ausente pero reconstruible: se calcula y persiste en el outcome."""

    def anchor_99(ticker: str) -> dict:
        return {"upside_pct": 99.0, "price": 10.0, "fair_price": 3.0}

    monkeypatch.setattr("apps.market.services.fair_value.fair_value", anchor_99)
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=300)
    outcome = _outcome(verdict, alpha_pct=1.0, premise=None)
    result = run_causal_backtest()
    outcome.refresh_from_db()
    assert outcome.premise_snapshot is not None
    assert outcome.premise_snapshot["gross_margin"] == pytest.approx(0.40)
    # upside 99 >= 0... no: 99 > 0 significa SIN cruce → VENCIDA con propuesta.
    assert result["transitions"][0]["to_state"] == "VENCIDA"
    assert len(result["proposals"]) == 1


@pytest.mark.django_db
def test_skip_when_verdict_date_has_no_statements() -> None:
    """Ni premise persistido ni reconstruible al veredicto: skip contado."""
    company = _company()
    _statements(
        company,
        period_end=date(2026, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=300)
    _outcome(verdict, alpha_pct=1.0, premise=None)
    result = run_causal_backtest()
    assert result["transitions"] == []
    assert result["skipped_no_data"] == 1
    outcome_row = VerdictOutcome.objects.first()
    assert outcome_row is not None
    assert outcome_row.premise_snapshot is None


@pytest.mark.django_db
def test_skip_when_current_snapshot_missing() -> None:
    """Premisa persistida pero sin statements vigentes: skip contado."""
    company = _company()
    verdict = _verdict(company, "BUY", days_ago=300)
    _outcome(verdict, alpha_pct=1.0, premise=_premise())
    result = run_causal_backtest()
    assert result["transitions"] == []
    assert result["skipped_no_data"] == 1


@pytest.mark.django_db
def test_financial_sic_skips_debt_rules() -> None:
    """D/E 11x es normal en banca: sin reglas de deuda para SIC financiero."""
    bank = _company("BANK")
    bank.sic = "6021"
    bank.save(update_fields=["sic"])
    before, after = _premise(de=10.0), _premise(de=11.2)
    assert deterioration(before, after, bank) == []
    assert deterioration(before, after, None) != []  # sin SIC conocido: la regla aplica


# --- hardening review: H1 (historia indestructible) + H2 (dato ausente) ------


@pytest.mark.django_db
def test_deleting_company_preserves_system_events() -> None:
    """H1: borrar la empresa NO borra la historia del evento (SET_NULL).

    La cadena verdict→outcome→transition es PROTECT (ver test siguiente), así
    que el SET_NULL se ejercita con un evento directo sobre la empresa.
    """
    company = _company()
    SystemEvent.objects.create(
        company=company,
        kind=SystemEvent.Kind.ERROR,
        message="evento de auditoría",
        payload={},
    )
    company.delete()
    event = SystemEvent.objects.filter(kind="error").first()
    assert event is not None
    assert event.company is None


@pytest.mark.django_db
def test_deleting_outcome_with_transitions_is_protected(monkeypatch) -> None:
    """H1: la tesis con historia no se puede borrar por accidente (PROTECT)."""
    from django.db.models import ProtectedError

    _anchor(monkeypatch, upside=-2.0)
    company = _company()
    _statements(
        company,
        period_end=date(2024, 12, 31),
        revenue=1_000.0,
        gross=400.0,
        liabilities=500.0,
        equity=1_000.0,
    )
    verdict = _verdict(company, "BUY", days_ago=300)
    outcome = _outcome(verdict, alpha_pct=1.0, premise=_premise())
    run_causal_backtest()
    assert ThesisTransition.objects.count() == 1
    with pytest.raises(ProtectedError):
        outcome.delete()


@pytest.mark.django_db
def test_missing_revenue_does_not_fabricate_contraction() -> None:
    """H2: total_revenue ausente en el statement actual NO es contracción -100%."""
    from apps.supply_chain.services.causal import premise_snapshot

    company = _company()
    _statement(
        company,
        "income",
        date(2023, 12, 31),
        {"total_revenue": 1_000.0, "total_gross_profit": 400.0},
    )
    # Statement actual sin total_revenue (dato ausente, no cero).
    _statement(company, "income", date(2024, 12, 31), {"total_gross_profit": 380.0})
    snapshot = premise_snapshot(company.id, date(2025, 6, 1))
    assert snapshot is not None
    assert snapshot["revenue_growth"] is None


@pytest.mark.django_db
def test_proposal_reuses_single_anchor_reading(monkeypatch) -> None:
    """M2: el upside de la propuesta viene del evidence del _classify (una lectura)."""
    from apps.supply_chain.services.causal import _classify

    company = _company()
    verdict = _verdict(company, "BUY", days_ago=300)
    outcome = _outcome(verdict, status="MATURED", alpha_pct=-1.0)
    outcome.thesis_state = "VIGENTE"
    before, after = _premise(), _premise()
    _anchor(monkeypatch, upside=40.0)
    state, _, evidence = _classify(outcome, verdict, before, after)
    assert state == "VENCIDA"
    assert evidence["upside_pct"] == pytest.approx(40.0)


# --- carrera de transición (Fase A, hallazgo A-3) ----------------------------


@pytest.mark.django_db(transaction=True)
def test_concurrent_transitions_persist_exactly_one() -> None:
    """Carrera A-3: dos monitores transicionan el MISMO outcome en paralelo.

    Sin lock, ambos leen thesis_state=VIGENTE antes de que cualquiera persista
    (barrera sincronizada en el create) y ambas filas se insertan: la máquina
    append-only queda con historia contradictoria (VIGENTE→CUMPLIDA y
    VIGENTE→INVALIDADA). Con select_for_update del outcome, el segundo hilo
    re-lee el estado ya terminal bajo lock y no persiste nada.
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connections

    from apps.supply_chain.services.causal import _transition

    company = _company("CARRERA")
    verdict = _verdict(company, "BUY", days_ago=300)
    outcome = VerdictOutcome.objects.create(verdict=verdict, thesis_state="VIGENTE")

    barrier = threading.Barrier(2, timeout=2)
    real_create = ThesisTransition.objects.create

    def racing_create(*args: object, **kwargs: object) -> ThesisTransition:
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait()  # en verde, el 2º hilo llega tarde y rompe la barrera
        return real_create(*args, **kwargs)

    monkeypatch_transition_create = racing_create
    original = ThesisTransition.objects.create
    ThesisTransition.objects.create = monkeypatch_transition_create  # ty: ignore[invalid-assignment]
    try:

        def run(state: str) -> bool:
            try:
                return _transition(outcome, state, f"razón {state}", {})
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, ["CUMPLIDA", "INVALIDADA"]))
    finally:
        ThesisTransition.objects.create = original  # ty: ignore[invalid-assignment]

    states = list(ThesisTransition.objects.values_list("to_state", flat=True))
    assert ThesisTransition.objects.count() == 1, f"HISTORIA CONTRADICTORIA: {states}"
    outcome.refresh_from_db()
    assert outcome.thesis_state in {"CUMPLIDA", "INVALIDADA"}
    assert any(results)
