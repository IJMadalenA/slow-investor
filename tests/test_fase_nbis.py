"""Fase N-bis — Oráculo Externo (yfinance), guardián 25x y ledger ABORTED_BY_RISK."""

from datetime import date
from decimal import Decimal

import pytest
from django.test import Client

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.fundamentals.services import intrinsic
from apps.fundamentals.services.intrinsic import upsert_valuation_fact
from apps.market.models import DailyPrice
from apps.market.services import reference_shares as ref_mod
from apps.supply_chain.models import VerdictOutcome
from apps.supply_chain.services.tribunal import TribunalResult
from apps.supply_chain.services.verdict_store import record_verdict
from apps.tactics.services.blueprint import generate_blueprint

# capturado en import (antes del autouse del conftest que lo anula)
REAL_REFERENCE_SHARES = ref_mod.reference_shares

pytestmark = pytest.mark.django_db


class FakeTicker:
    """Ticker falso: la referencia del Oráculo sin red."""

    shares = 4_163_936_762

    @staticmethod
    def info():
        return {"sharesOutstanding": FakeTicker.shares}


class FakeYf:
    Ticker = staticmethod(lambda symbol: FakeTicker())


def _company_with_statements(ticker: str, statement_shares: float) -> Company:
    company = Company.objects.create(
        ticker=ticker, name=f"{ticker} Corp", exchange="NASDAQ", cik=f"0{ticker[:4]}"
    )
    for stype in ("income", "balance", "cash"):
        Statement.objects.create(
            company=company,
            period_end=date(2026, 6, 30),
            statement_type=stype,
            fiscal_period="FY",
            fiscal_year=2026,
            currency="USD",
            data={
                "period_ending": "2026-06-30",
                "weighted_ave_diluted_shares_os": statement_shares,
                "weighted_ave_basic_shares_os": statement_shares,
                "diluted_eps": 2.46,
                "net_income": 59_688_000_000.0,
                "total_revenue": 200_000_000_000.0,
                "total_equity": 100_000_000_000.0,
                "goodwill": 0.0,
                "intangible_assets": 0.0,
                "total_assets": 150_000_000_000.0,
                "net_cash_from_operating_activities": 60_000_000_000.0,
                "purchase_of_plant_property_and_equipment": -10_000_000_000.0,
                "cash_and_equivalents": 20_000_000_000.0,
            },
        )
    return company


def _price(ticker: str, close: float) -> None:
    DailyPrice.objects.create(
        company=Company.objects.get(ticker=ticker),
        trade_date=date(2026, 9, 2),
        open=close,
        high=close * 1.01,
        low=close * 0.99,
        close=close,
        volume=1_000_000,
    )


@pytest.fixture
def _no_telegram(monkeypatch):
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: True)


def test_reference_shares_cached(monkeypatch) -> None:
    """NB-1: una sola llamada yf por ticker — el cache 24h evita repetir."""
    import sys

    calls: list[str] = []

    class CountingTicker:
        def __init__(self):
            self.info = {"sharesOutstanding": 4_163_936_762}

    class CountingYf:
        Ticker = staticmethod(lambda symbol: calls.append(symbol) or CountingTicker())

    monkeypatch.setitem(sys.modules, "yfinance", CountingYf)
    # restaura el REAL (el autouse del conftest lo anula por defecto)
    monkeypatch.setattr(ref_mod, "reference_shares", REAL_REFERENCE_SHARES)
    assert ref_mod.reference_shares("NFLX") == 4_163_936_762
    assert ref_mod.reference_shares("NFLX") == 4_163_936_762
    assert len(calls) == 1


@pytest.mark.usefixtures("_no_telegram")
def test_anchor_uses_market_reference_for_over_scaled_statements(
    admin_client: Client, monkeypatch
) -> None:
    """NFLX-like: statement 24.5B vs mercado 4.16B → el ancla se calcula con
    la referencia; el EPS del filing queda intrínsecamente unitario."""
    _company_with_statements("NBIX1", statement_shares=24_285_000_000.0)
    _price("NBIX1", 82.36)
    monkeypatch.setattr(ref_mod, "reference_shares", lambda ticker: 4_163_936_762)

    fact = upsert_valuation_fact(Company.objects.get(ticker="NBIX1"), force=True)

    assert fact is not None
    assert fact.shares_outstanding_diluted == Decimal("4163936762")
    # la basura x5.87 desaparece: el FV ya no está deprimido
    assert fact.fair_value is not None
    # Fase Z: negocio ligero (sin SIC) → el DCF es el ancla (174.97);
    # Graham = sqrt(22.5 x EPS(2.46) x BVPS(100B/4.164B = 24.02)) queda
    # como dato secundario (36.4591, lo que el viejo min() aplastaba).
    # DCF 2 fases (Reapertura Táctica): el valor por acción con shares de
    # referencia sube (~287) — mismo hecho, nueva matemática.
    assert fact.fair_value == Decimal("287.0906")
    assert fact.model_used == "dcf"
    assert fact.graham_value == Decimal("36.4591")


@pytest.mark.usefixtures("_no_telegram")
def test_anchor_keeps_statement_shares_when_yf_fails(admin_client: Client, monkeypatch) -> None:
    """NB-1 fallback: yf caído → statement shares + guardián 25x vela."""
    _company_with_statements("NBIX2", statement_shares=24_285_000_000.0)
    _price("NBIX2", 82.36)

    monkeypatch.setattr(ref_mod, "reference_shares", lambda ticker: None)
    fact = upsert_valuation_fact(Company.objects.get(ticker="NBIX2"), force=True)
    assert fact is not None
    # NB-3 no puede distinguir esta basura (x5.5 del mercado < 25x): la
    # degradacion honesta — la escala enferma persiste y queda auditada.
    assert fact.shares_outstanding_diluted == Decimal("24285000000")
    # Fase Z: ancla = DCF con shares enfermos (30.0009); el Graham 15.0969
    # queda como dato secundario.
    assert fact.fair_value == Decimal("49.2249")  # misma ley nueva de anclas
    assert fact.model_used == "dcf"
    assert fact.graham_value == Decimal("15.0969")


@pytest.mark.usefixtures("_no_telegram")
def test_anchor_purged_when_fv_25x_off_market(admin_client: Client, monkeypatch) -> None:
    """NB-3: FV a más de 25x del cierre → purga DATA_CORRUPTED."""
    _company_with_statements("NBIX3", statement_shares=24_285_000_000.0)
    _price("NBIX3", 82.36)

    monkeypatch.setattr(ref_mod, "reference_shares", lambda ticker: 24_285_000_000)
    monkeypatch.setattr(
        intrinsic,
        "calculate_intrinsic_value",
        lambda facts, sic="", **_: {
            "dcf_value": Decimal("3000.0000"),
            "graham_value": Decimal("3000.0000"),
            "fair_value": Decimal("3000.0000"),
            "model_used": "graham",
            "warnings": [],
        },
    )
    fact = upsert_valuation_fact(Company.objects.get(ticker="NBIX3"), force=True)
    assert fact is not None
    assert fact.fair_value is None
    assert fact.model_used == "DATA_CORRUPTED"
    assert any("DATA_CORRUPTED" in w for w in (fact.warnings or []))


@pytest.mark.usefixtures("_no_telegram")
def test_anchor_persists_when_ratio_is_healthy(admin_client: Client, monkeypatch) -> None:
    """NVDA-like: statement y mercado cuadran (0.6%) → ancla persistida."""
    _company_with_statements("NVDAOK", statement_shares=24_285_000_000.0)
    # Fase Z: el ancla del ligero es el DCF — el FCF del fixture se sube para
    # que el DCF/share (229.71 con FCF 390B) viva cerca del cierre 224.65 y
    # el ratio pase el guardián de 25x (con el FCF viejo, 2.07/share, el
    # guardián lo purgaría legítimamente: un DCF a 0.009x del mercado ES
    # basura de datos).
    for st in Statement.objects.filter(company__ticker="NVDAOK"):
        d = dict(st.data or {})
        d["net_cash_from_operating_activities"] = 400_000_000_000.0
        st.data = d
        st.save(update_fields=["data", "updated_at"])
    _price("NVDAOK", 224.65)
    monkeypatch.setattr(ref_mod, "reference_shares", lambda ticker: 24_147_000_000)

    fact = upsert_valuation_fact(Company.objects.get(ticker="NVDAOK"), force=True)
    assert fact is not None
    assert fact.shares_outstanding_diluted == Decimal("24147000000")
    assert fact.fair_value == Decimal("380.5166")  # DCF sano (ley nueva) → persiste


@pytest.mark.usefixtures("_no_telegram")
def test_rddt_aborted_by_risk_leaves_system_event(admin_client: Client, monkeypatch) -> None:
    """NB-5 → Reapertura Táctica: FCF negativo (pre-rentabilidad) → ancla
    Graham (34) < precio (156) → la COMPUERTA ontológica aborta y deja
    rastro en el ledger (el motivo cambió: precio ≥ FV, no SL negativo)."""
    _company_with_statements("RDDTO", statement_shares=202_029_721.0)
    for st in Statement.objects.filter(company__ticker="RDDTO"):
        d = dict(st.data or {})
        d["diluted_eps"] = 1.24
        d["total_equity"] = 6_060_000_000.0
        # Fase Z: FCF negativo (RDDT pre-rentabilidad) → DCF inválido → la
        # ancla cae al Graham (34.03) y el abort ABORTED_BY_RISK se conserva.
        d["net_cash_from_operating_activities"] = -5_000_000_000.0
        st.data = d
        st.save(update_fields=["data", "updated_at"])
    _price("RDDTO", 156.10)
    monkeypatch.setattr(ref_mod, "reference_shares", lambda ticker: 146_103_200)
    monkeypatch.setattr("apps.tactics.services.blueprint.atr_svc.atr", lambda rows, period: 9.40)
    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("3202.10"), "drill"),
    )
    upsert_valuation_fact(Company.objects.get(ticker="RDDTO"), force=True)
    record_verdict(
        TribunalResult(
            ticker="RDDTO",
            quant="t",
            supply="t",
            geopolitical="t",
            devil="t",
            verdict="SPECULATIVE_BUY",
            rationale="radiactivo",
            model="test",
        ),
        source="drill",
    )
    from apps.supply_chain.services.outcomes import ensure_outcomes

    ensure_outcomes()
    outcome = VerdictOutcome.objects.get(verdict__company__ticker="RDDTO")
    bp = generate_blueprint(outcome)
    assert bp is None
    event = (
        SystemEvent.objects.filter(
            kind=SystemEvent.Kind.TACTICS, message__contains="sin margen de seguridad"
        )
        .order_by("-created_at")
        .first()
    )
    assert event is not None
    assert "≥ FV" in event.message
    assert event.company.ticker == "RDDTO"
