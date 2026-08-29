"""Tests del monitor de prudencia (Fase 57, Bloque B): inflexiones y scorecard."""

from __future__ import annotations

from datetime import date, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone as dj_timezone

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services.inflections import (
    emit_proposal,
    run_prudence_monitor,
    scan_fundamental_inflections,
)
from apps.supply_chain.services.scorecard_guard import audit_scorecard_health

# --- fixtures ---------------------------------------------------------------


def _company(ticker: str, sic: str = "") -> Company:
    return Company.objects.create(ticker=ticker, sic=sic)


def _income(
    company: Company,
    period_end: date,
    revenue: float,
    gross: float,
    *,
    quarter: bool = False,
) -> None:
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=period_end,
        fiscal_period="Q1" if quarter else "FY",
        data={"total_revenue": revenue, "total_gross_profit": gross},
    )


def _balance(
    company: Company,
    period_end: date,
    liabilities: float,
    equity: float,
    *,
    inventory: float | None = None,
) -> None:
    data: dict = {"total_liabilities": liabilities, "total_equity": equity}
    if inventory is not None:
        data["net_inventory"] = inventory
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end=period_end,
        fiscal_period="Q1" if quarter_flag(period_end) else "FY",
        data=data,
    )


def quarter_flag(period_end: date) -> bool:
    return (period_end.month, period_end.day) == (3, 31)


def _verdict(company: Company, verdict: str, days_ago: int) -> TribunalVerdict:
    row = TribunalVerdict.objects.create(
        company=company, source="hunt", verdict=verdict, rationale="r"
    )
    TribunalVerdict.objects.filter(pk=row.pk).update(
        created_at=dj_timezone.now() - timedelta(days=days_ago)
    )
    return row


@pytest.fixture
def no_ingestion(monkeypatch):
    """Sin red: la ingesta trimestral del monitor es un no-op en tests."""
    from apps.supply_chain.services import inflections

    monkeypatch.setattr(inflections, "_ensure_quarterly_statements", lambda tickers: None)


# --- techo BUY ---------------------------------------------------------------


@pytest.mark.django_db
def test_buy_margin_contraction_triggers_trim(no_ingestion) -> None:
    """Margen bruto cayendo ≥1.5pp YoY → CONSIDER_TRIM_OR_SELL."""
    company = _company("CEIL")
    _verdict(company, "BUY", days_ago=100)
    _income(company, date(2023, 12, 31), revenue=1_000.0, gross=400.0)
    _income(company, date(2024, 12, 31), revenue=1_000.0, gross=300.0)  # 40% → 30%
    _balance(company, date(2024, 12, 31), liabilities=400.0, equity=1_000.0)
    proposals = scan_fundamental_inflections(ingest_quarters=False)
    assert len(proposals) == 1
    assert proposals[0]["action"] == "CONSIDER_TRIM_OR_SELL"
    assert "margen bruto" in proposals[0]["reason"]
    assert "-10.0" in proposals[0]["reason"]


@pytest.mark.django_db
def test_buy_quarterly_margin_contraction_triggers(no_ingestion) -> None:
    """Con ≥2 trimestres la granularidad es 10-Q: caída acumulada 2 periodos."""
    company = _company("QTRC")
    _verdict(company, "SPECULATIVE_BUY", days_ago=100)
    for i, gross in enumerate((400.0, 360.0, 300.0)):  # 40 → 36 → 30: -10pp/2Q
        _income(company, date(2025, 3 + i, 1), revenue=1_000.0, gross=gross, quarter=True)
    _balance(company, date(2025, 5, 1), liabilities=400.0, equity=1_000.0)
    proposals = scan_fundamental_inflections(ingest_quarters=False)
    assert len(proposals) == 1
    assert proposals[0]["signals"]["granularity"] == "quarter"


@pytest.mark.django_db
def test_buy_inventory_bloating_with_deceleration_triggers(no_ingestion) -> None:
    """Inventario +30% YoY con crecimiento desacelerando → segunda rama del OR."""
    company = _company("INVL")
    _verdict(company, "BUY", days_ago=100)
    _income(company, date(2022, 12, 31), revenue=800.0, gross=320.0)
    _income(company, date(2023, 12, 31), revenue=1_000.0, gross=400.0)  # +25%
    _income(company, date(2024, 12, 31), revenue=1_050.0, gross=420.0)  # +5%: desacelera
    _balance(company, date(2023, 12, 31), liabilities=400.0, equity=1_000.0, inventory=100.0)
    _balance(company, date(2024, 12, 31), liabilities=400.0, equity=1_000.0, inventory=130.0)
    proposals = scan_fundamental_inflections(ingest_quarters=False)
    assert len(proposals) == 1
    assert "inventario" in proposals[0]["reason"]


@pytest.mark.django_db
def test_buy_inventory_without_deceleration_is_silent(no_ingestion) -> None:
    """Inventario creciendo pero ingresos acelerando: demanda sana, no techo."""
    company = _company("INVG")
    _verdict(company, "BUY", days_ago=100)
    _income(company, date(2022, 12, 31), revenue=800.0, gross=320.0)
    _income(company, date(2023, 12, 31), revenue=1_000.0, gross=400.0)
    _income(company, date(2024, 12, 31), revenue=1_400.0, gross=560.0)  # +40%: acelera
    _balance(company, date(2023, 12, 31), liabilities=400.0, equity=1_000.0, inventory=100.0)
    _balance(company, date(2024, 12, 31), liabilities=400.0, equity=1_000.0, inventory=140.0)
    assert scan_fundamental_inflections(ingest_quarters=False) == []


@pytest.mark.django_db
def test_healthy_buy_is_silent(no_ingestion) -> None:
    company = _company("HLTY")
    _verdict(company, "STRONG_BUY", days_ago=100)
    _income(company, date(2023, 12, 31), revenue=1_000.0, gross=400.0)
    _income(company, date(2024, 12, 31), revenue=1_100.0, gross=450.0)
    _balance(company, date(2024, 12, 31), liabilities=400.0, equity=1_000.0)
    assert scan_fundamental_inflections(ingest_quarters=False) == []


# --- reversión SELL (conjuntiva estricta) ------------------------------------


def _seed_recovering_sell(company: Company) -> None:
    """Balance y márgenes en recuperación completa (las 3 señales en verde)."""
    _income(company, date(2022, 12, 31), revenue=900.0, gross=250.0)  # 27.8%
    _income(company, date(2023, 12, 31), revenue=1_000.0, gross=300.0)  # 30%
    _income(company, date(2024, 12, 31), revenue=1_200.0, gross=400.0)  # 33.3% (+3.3pp)
    # crecimiento: +11.1% → +20%: acelerando
    _balance(company, date(2024, 12, 31), liabilities=800.0, equity=1_000.0)  # D/E 0.8


@pytest.mark.django_db
def test_sell_full_recovery_triggers_reevaluate(no_ingestion) -> None:
    company = _company("REV")
    _verdict(company, "SELL", days_ago=120)
    _seed_recovering_sell(company)
    proposals = scan_fundamental_inflections(ingest_quarters=False)
    assert len(proposals) == 1
    assert proposals[0]["action"] == "RE_EVALUATE_TRIBUNAL"
    assert proposals[0]["signals"]["debt_to_equity"] == 0.8


@pytest.mark.django_db
def test_sell_recovery_debt_still_high_is_silent(no_ingestion) -> None:
    """1 de 3 falla (D/E ≥ 1.0): la conjuntiva estricta no dispara."""
    company = _company("REVD")
    _verdict(company, "SELL", days_ago=120)
    _income(company, date(2022, 12, 31), revenue=900.0, gross=250.0)
    _income(company, date(2023, 12, 31), revenue=1_000.0, gross=300.0)
    _income(company, date(2024, 12, 31), revenue=1_200.0, gross=400.0)
    _balance(company, date(2024, 12, 31), liabilities=1_500.0, equity=1_000.0)  # D/E 1.5
    assert scan_fundamental_inflections(ingest_quarters=False) == []


@pytest.mark.django_db
def test_sell_recovery_margin_flat_is_silent(no_ingestion) -> None:
    """1 de 3 falla (margen +0pp < 2pp)."""
    company = _company("REVM")
    _verdict(company, "TOXIC", days_ago=120)
    _income(company, date(2022, 12, 31), revenue=800.0, gross=250.0)  # 31.2%
    _income(company, date(2023, 12, 31), revenue=900.0, gross=270.0)  # 30%
    _income(company, date(2024, 12, 31), revenue=1_200.0, gross=360.0)  # 30%: +0pp
    _balance(company, date(2024, 12, 31), liabilities=800.0, equity=1_000.0)
    assert scan_fundamental_inflections(ingest_quarters=False) == []


@pytest.mark.django_db
def test_sell_recovery_revenue_decelerating_is_silent(no_ingestion) -> None:
    """1 de 3 falla (ingresos desacelerando: +30% → +10%)."""
    company = _company("REVG")
    _verdict(company, "SELL", days_ago=120)
    _income(company, date(2022, 12, 31), revenue=770.0, gross=230.0)
    _income(company, date(2023, 12, 31), revenue=1_000.0, gross=330.0)  # +30%
    _income(company, date(2024, 12, 31), revenue=1_100.0, gross=400.0)  # +10%: desacelera
    _balance(company, date(2024, 12, 31), liabilities=800.0, equity=1_000.0)
    assert scan_fundamental_inflections(ingest_quarters=False) == []


@pytest.mark.django_db
def test_recent_sell_is_not_reexamined(no_ingestion) -> None:
    """SELL con <90 días: fuera del radar de reversión (ruido)."""
    company = _company("FRES")
    _verdict(company, "SELL", days_ago=30)
    _seed_recovering_sell(company)
    assert scan_fundamental_inflections(ingest_quarters=False) == []


# --- idempotencia por huella causal ------------------------------------------


@pytest.mark.django_db
def test_dedup_same_conditions_never_reproposes(no_ingestion) -> None:
    company = _company("DEDU")
    _verdict(company, "BUY", days_ago=100)
    _income(company, date(2023, 12, 31), revenue=1_000.0, gross=400.0)
    _income(company, date(2024, 12, 31), revenue=1_000.0, gross=300.0)
    _balance(company, date(2024, 12, 31), liabilities=400.0, equity=1_000.0)
    first = scan_fundamental_inflections(ingest_quarters=False)
    second = scan_fundamental_inflections(ingest_quarters=False)
    assert len(first) == 1
    assert second == []
    assert SystemEvent.objects.filter(kind="proposal").count() == 1


@pytest.mark.django_db
def test_dedup_changed_conditions_reproposes() -> None:
    """Las condiciones empeoran → nueva huella → nueva propuesta."""
    company = _company("CHNG")
    emit_proposal(company, "CONSIDER_TRIM_OR_SELL", "margen -2.0pp", {"margin_drop_pp": -2.0})
    created = emit_proposal(
        company, "CONSIDER_TRIM_OR_SELL", "margen -4.5pp", {"margin_drop_pp": -4.5}
    )
    assert created is True
    assert SystemEvent.objects.filter(kind="proposal").count() == 2


@pytest.mark.django_db
def test_dedup_same_fingerprint_rejected() -> None:
    company = _company("SAME")
    assert emit_proposal(company, "ACT", "razón", {"x": 1}) is True
    assert emit_proposal(company, "ACT", "razón", {"x": 1}) is False


# --- vigilante del scorecard -------------------------------------------------


_OUTCOME_SEQ = {"n": 0}


def _outcome(verdict: str, source: str, alpha: float) -> None:
    from apps.market.models import DailyPrice
    from apps.supply_chain.models import VerdictOutcome

    _OUTCOME_SEQ["n"] += 1
    company = _company(f"S{_OUTCOME_SEQ['n']:04d}")
    row = TribunalVerdict.objects.create(
        company=company,
        source=source,
        verdict=verdict,
        rationale="r",
        model=f"model-{_OUTCOME_SEQ['n']}",
    )
    TribunalVerdict.objects.filter(pk=row.pk).update(
        created_at=dj_timezone.now() - timedelta(days=200)
    )
    DailyPrice.objects.create(company=company, trade_date=date(2025, 6, 1), close=100.0)
    VerdictOutcome.objects.create(
        verdict=row,
        status="MATURED",
        alpha_pct=alpha,
        base_date=date(2025, 6, 1),
        final_date=date(2025, 12, 1),
        base_price=100.0,
        final_price=100.0,
    )


@pytest.mark.django_db
def test_scorecard_degraded_source_triggers(no_ingestion) -> None:
    """Fuente con 5 veredictos madurados y hit-rate 0% (< 40%) → propuesta."""
    from apps.supply_chain.services.outcomes import ensure_outcomes

    for _ in range(5):
        _outcome("BUY", "hunt", -10.0)  # BUY con alpha negativo: 5 misses
    ensure_outcomes()
    proposals = audit_scorecard_health()
    assert len(proposals) == 1
    assert proposals[0]["group"] == "by_source"
    assert proposals[0]["entity"] == "hunt"
    assert proposals[0]["hit_rate"] == 0.0
    assert "AUDITORÍA DE PRECISIÓN" in proposals[0]["text"]
    assert (
        SystemEvent.objects.filter(kind="proposal", dedup_key__startswith="SCORECARD").count() == 1
    )


@pytest.mark.django_db
def test_scorecard_small_sample_suppressed(no_ingestion) -> None:
    """N=4 < 5: muestra insuficiente, sin propuesta aunque el hit-rate sea 0%."""
    from apps.supply_chain.services.outcomes import ensure_outcomes

    for _ in range(4):
        _outcome("BUY", "monitor", -10.0)
    ensure_outcomes()
    assert audit_scorecard_health() == []


@pytest.mark.django_db
def test_scorecard_healthy_source_silent(no_ingestion) -> None:
    from apps.supply_chain.services.outcomes import ensure_outcomes

    for _ in range(5):
        _outcome("BUY", "evaluate", 10.0)  # 5 hits: 100%
    ensure_outcomes()
    assert audit_scorecard_health() == []


@pytest.mark.django_db
def test_scorecard_dedup_persists_across_runs(no_ingestion) -> None:
    from apps.supply_chain.services.outcomes import ensure_outcomes

    for _ in range(5):
        _outcome("BUY", "calibrate", -10.0)
    ensure_outcomes()
    assert len(audit_scorecard_health()) == 1
    assert audit_scorecard_health() == []  # misma huella: silencio


# --- runner y comando --------------------------------------------------------


@pytest.mark.django_db
def test_runner_consolidates_and_sends(no_ingestion, monkeypatch) -> None:
    company = _company("CONS")
    _verdict(company, "BUY", days_ago=100)
    _income(company, date(2023, 12, 31), revenue=1_000.0, gross=400.0)
    _income(company, date(2024, 12, 31), revenue=1_000.0, gross=300.0)
    _balance(company, date(2024, 12, 31), liabilities=400.0, equity=1_000.0)
    from apps.supply_chain.services.outcomes import ensure_outcomes

    for _ in range(5):
        _outcome("BUY", "hunt", -10.0)
    ensure_outcomes()
    sent: list[str] = []
    from apps.core.services import alerts

    monkeypatch.setattr(alerts, "send_telegram_alert", lambda text: sent.append(text) or True)
    result = run_prudence_monitor()
    assert result["alerted"] is True
    assert sent[0].startswith("🧭 PRUDENCIA — 2 propuesta(s)")
    assert "💡 CONS: CONSIDER_TRIM_OR_SELL" in sent[0]
    assert "AUDITORÍA DE PRECISIÓN" in sent[0]


@pytest.mark.django_db
def test_runner_silent_when_nothing_crosses(no_ingestion, monkeypatch) -> None:
    sent: list[str] = []
    from apps.core.services import alerts

    monkeypatch.setattr(alerts, "send_telegram_alert", lambda text: sent.append(text) or True)
    result = run_prudence_monitor()
    assert result["message"] == ""
    assert result["alerted"] is False
    assert sent == []


@pytest.mark.django_db
def test_command_prints_summary(no_ingestion, monkeypatch) -> None:
    out = StringIO()
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: True)
    company = _company("CMDC")
    _verdict(company, "BUY", days_ago=100)
    _income(company, date(2023, 12, 31), revenue=1_000.0, gross=400.0)
    _income(company, date(2024, 12, 31), revenue=1_000.0, gross=300.0)
    _balance(company, date(2024, 12, 31), liabilities=400.0, equity=1_000.0)
    call_command("run_prudence_monitor", stdout=out)
    assert "Prudencia" in out.getvalue()
    assert "CONSIDER_TRIM_OR_SELL" in out.getvalue()


# --- aristas para cobertura completa -----------------------------------------


def test_div_edges() -> None:
    from apps.supply_chain.services.inflections import _div

    assert _div(1, "x") is None
    assert _div("x", 1) is None
    assert _div(1, 0) is None
    assert _div(1, 4) == 0.25


@pytest.mark.django_db
def test_growth_series_prefers_five_quarters(no_ingestion) -> None:
    """Con ≥5 trimestres la granularidad es trimestral (crecimiento secuencial)."""
    from apps.supply_chain.services.inflections import _growth_series

    company = _company("GROW")
    for i in range(5):
        _income(company, date(2024, 1 + i, 1), revenue=1_000.0 + i * 100, gross=400.0, quarter=True)
    growths, gran = _growth_series(company)
    assert gran == "quarter"
    assert growths == pytest.approx([0.1, 100 / 1100, 100 / 1200, 100 / 1300])


@pytest.mark.django_db
def test_yoy_inventory_without_prior_year_is_none(no_ingestion) -> None:
    """Dos balances a menos de 350 días: no hay YoY, la rama se salta."""
    from apps.supply_chain.services.inflections import _yoy_inventory

    company = _company("INVA")
    _balance(company, date(2024, 12, 31), liabilities=400.0, equity=1_000.0, inventory=100.0)
    _balance(company, date(2024, 6, 30), liabilities=400.0, equity=1_000.0, inventory=200.0)
    assert _yoy_inventory(company) is None


@pytest.mark.django_db
def test_yoy_inventory_missing_field_is_none(no_ingestion) -> None:
    """Balances sin net_inventory: ausencia ≠ acumulación (doctrina)."""
    from apps.supply_chain.services.inflections import _yoy_inventory

    company = _company("INVB")
    _balance(company, date(2023, 12, 31), liabilities=400.0, equity=1_000.0)
    _balance(company, date(2024, 12, 31), liabilities=400.0, equity=1_000.0)
    assert _yoy_inventory(company) is None


@pytest.mark.django_db
def test_debt_to_equity_without_balance_is_none() -> None:
    from apps.supply_chain.services.inflections import _debt_to_equity

    assert _debt_to_equity(_company("NOBA")) is None


@pytest.mark.django_db
def test_active_position_enters_buy_watch(no_ingestion) -> None:
    """Posición ACTIVE sin veredicto: también se vigila su techo operativo."""
    from apps.portfolio.models import Position

    company = _company("POSN")
    _income(company, date(2023, 12, 31), revenue=1_000.0, gross=400.0)
    _income(company, date(2024, 12, 31), revenue=1_000.0, gross=300.0)
    _balance(company, date(2024, 12, 31), liabilities=400.0, equity=1_000.0)
    Position.objects.create(
        company=company,
        average_buy_price=10,
        shares=100,
        entry_date=date(2025, 1, 1),
        status=Position.Status.ACTIVE,
    )
    proposals = scan_fundamental_inflections(ingest_quarters=False)
    assert len(proposals) == 1
    assert proposals[0]["action"] == "CONSIDER_TRIM_OR_SELL"


@pytest.mark.django_db
def test_quarterly_ingestion_runs_and_never_raises(monkeypatch) -> None:
    """Ingesta trimestral acotada: éxito y fallo de red son silenciosos."""
    from apps.fundamentals.services import statements as statements_svc
    from apps.supply_chain.services import inflections

    calls: list[str] = []

    def ok_ingest(ticker, statement_type, *, period="annual"):
        calls.append(f"{ticker}:{statement_type}:{period}")
        return (1, 0)

    def boom(ticker, statement_type, *, period="annual"):
        raise RuntimeError("SEC down")

    monkeypatch.setattr(statements_svc, "ingest_statements", ok_ingest)
    inflections._ensure_quarterly_statements(["OKAY"])
    assert calls == ["OKAY:income:quarter"]
    monkeypatch.setattr(statements_svc, "ingest_statements", boom)
    inflections._ensure_quarterly_statements(["BOOM"])  # no lanza
