"""Fase Z — Liberación ontológica del valor y ejecución explícita.

1. La ancla se asigna por naturaleza del negocio (Fase Z): DCF como ancla
   principal absoluta para el negocio ligero/moderno — un modelo de 1934 no
   gobierna un negocio de 2026; mixto min(DCF, Graham) solo para el pesado
   (banca, seguros, REITs, inmobiliarias) cuyo libro tangible domina.
2. TradeBlueprint.get_human_summary: la tesis de ejecución en frase humana
   literal, directa y exacta.
"""

from datetime import date
from decimal import Decimal

import pytest
from django.test import Client

from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.fundamentals.services.intrinsic import (
    calculate_intrinsic_value,
    upsert_valuation_fact,
)
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.tactics.models import TradeBlueprint

D = Decimal

pytestmark = pytest.mark.django_db


# --- Z-1: asignación ontológica del ancla -----------------------------------


def _facts(**kw):
    """FCF alto, book bajo: el DCF (330+) gana y el Graham (33.54) pierde."""
    base = {
        "fcf": D("1000"),
        "net_debt": D("0"),
        "shares_outstanding_diluted": D("40"),
        "eps_diluted": D("2"),
        "tangible_book_value": D("1000"),  # BVPS 25
    }
    base.update(kw)
    return base


def test_light_business_anchor_is_dcf_even_when_graham_is_lower() -> None:
    """Z-1: tech (SIC 7372) — Graham (33.54) NO gobierna: el ancla es el DCF.

    La vieja regla min() aplastaba la ancla al Graham 1934; el negocio de
    2026 se valora por sus flujos, no por su libro."""
    result = calculate_intrinsic_value(_facts(), sic="7372")
    assert result["dcf_value"] is not None
    assert result["dcf_value"] > result["graham_value"]
    assert result["fair_value"] == result["dcf_value"]
    assert result["model_used"] == "dcf"


def test_light_business_without_sic_defaults_to_dcf() -> None:
    """SIC vacío → regla general por defecto: DCF ancla principal."""
    result = calculate_intrinsic_value(_facts())
    assert result["fair_value"] == result["dcf_value"]
    assert result["model_used"] == "dcf"


def test_garbage_sic_defaults_to_dcf() -> None:
    """SIC no numérico → no pesada → DCF."""
    result = calculate_intrinsic_value(_facts(), sic="abc")
    assert result["fair_value"] == result["dcf_value"]


def test_heavy_bank_keeps_prudent_min() -> None:
    """Z-2: banca (SIC 6021) — el libro tangible domina → mixto min()."""
    result = calculate_intrinsic_value(_facts(), sic="6021")
    assert result["fair_value"] == min(result["dcf_value"], result["graham_value"])
    assert result["fair_value"] == result["graham_value"]
    assert result["model_used"] == "graham"


def test_reit_is_heavy() -> None:
    """Z-2: inmobiliaria/REIT (SIC 6512, hueco del is_financial_sic) → mixto."""
    result = calculate_intrinsic_value(_facts(), sic="6512")
    assert result["fair_value"] == result["graham_value"]
    assert result["model_used"] == "graham"


def test_insurance_is_heavy() -> None:
    result = calculate_intrinsic_value(_facts(), sic="6331")
    assert result["fair_value"] == result["graham_value"]


def test_light_falls_back_to_graham_when_dcf_invalid() -> None:
    """DCF no computable (FCF negativo) → Graham como único ancla (F58)."""
    result = calculate_intrinsic_value(_facts(fcf=D("-10")), sic="7372")
    assert result["dcf_value"] is None
    assert result["fair_value"] == result["graham_value"]
    assert result["model_used"] == "graham"


# --- Z-1 en producción: el upsert pasa el SIC de la empresa ------------------


def _company_with_statements(ticker: str, statement_shares: float, sic: str) -> Company:
    company = Company.objects.create(
        ticker=ticker,
        name=f"{ticker} Corp",
        exchange="NASDAQ",
        cik=f"0{ticker[:4]}",
        sic=sic,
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


@pytest.mark.usefixtures("_no_market_reference")
def test_upsert_light_company_anchors_at_dcf(admin_client: Client) -> None:
    """Z-1 extremo a extremo: SIC 7372 en la empresa → el fact cobra DCF,
    Graham queda como dato secundario (antes el min() lo aplastaba)."""
    company = _company_with_statements("ZLIGHT", 4_163_936_762.0, sic="7372")
    fact = upsert_valuation_fact(company, force=True)
    assert fact is not None
    assert fact.model_used == "dcf"
    assert fact.fair_value == fact.dcf_value
    # el Graham secundario se conserva como dato estadístico
    assert fact.graham_value is not None


# --- Z-3: get_human_summary --------------------------------------------------


def _company(ticker: str) -> Company:
    return Company.objects.create(ticker=ticker, name=f"{ticker} Corp", exchange="NASDAQ")


def _blueprint(**kw) -> TradeBlueprint:
    """Blueprint en memoria (sin DB): la frase no depende de la persistencia."""
    company = Company(ticker="ZTEST", name="Z Corp")
    verdict = TribunalVerdict(company=company, verdict="BUY")
    outcome = VerdictOutcome(verdict=verdict, thesis_state="VIGENTE")
    fields = {
        "outcome": outcome,
        "atr_value": D("1.0000"),
        "atr_period": 14,
        "atr_multiple": D("2.00"),
        "entry_price": D("40.0000"),
        "fair_value_price": D("43.3000"),
        "equity_value": D("3202.10"),
        "risk_pct": D("1.00"),
        "sl_price": D("37.8000"),
        "stop_distance": D("2.2000"),
        "tp_price": D("43.3000"),
        "shares": 14,
        "capital_at_risk": D("30.80"),
        "position_value": D("560.00"),
        "limit_price": D("40.0000"),
        "oco_spec": {},
        "status": TradeBlueprint.Status.GENERATED,
    }
    fields.update(kw)
    return TradeBlueprint(**fields)


def test_human_summary_generated_uses_entry_price() -> None:
    """GENERATED: la entrada hablada es el precio que el mercado ya da."""
    bp = _blueprint()
    assert bp.get_human_summary == (
        "Compra ZTEST a 40.00. Asumimos una fluctuación del 2.5%; "
        "si baja a 37.80 mínimo, retiras para no perder más y si sube a "
        "43.30 máximos, retiras para no arriesgar las ganancias."
    )


def test_human_summary_resting_uses_limit_price() -> None:
    """RESTING: la entrada hablada es el LIMIT de reposo que espera al ancla."""
    bp = _blueprint(
        status=TradeBlueprint.Status.RESTING,
        entry_price=D("40.0000"),
        limit_price=D("38.0000"),
    )
    # 1 ATR sobre el LIMIT 38.00 = 2.6315...% → 2.6%
    assert bp.get_human_summary == (
        "Compra ZTEST a 38.00. Asumimos una fluctuación del 2.6%; "
        "si baja a 37.80 mínimo, retiras para no perder más y si sube a "
        "43.30 máximos, retiras para no arriesgar las ganancias."
    )


def test_human_summary_atr_pct_uses_spoken_entry_not_frozen_entry() -> None:
    """El % se calcula sobre la entrada HABLADA (limit si RESTING)."""
    bp = _blueprint(
        status=TradeBlueprint.Status.RESTING,
        limit_price=D("20.0000"),
        atr_value=D("0.5000"),
    )
    assert "del 2.5%;" in bp.get_human_summary


# --- precio de mercado y brecha (petición del operador, Fase N-Deep) ---------


@pytest.mark.django_db
def test_market_price_returns_latest_close(admin_client: Client) -> None:
    from datetime import date as _date

    from apps.market.models import DailyPrice

    company = _company("MKT1")
    DailyPrice.objects.create(
        company=company,
        trade_date=_date(2026, 9, 1),
        open=80.0,
        high=83.0,
        low=79.0,
        close=82.36,
        volume=1_000_000,
    )
    DailyPrice.objects.create(
        company=company,
        trade_date=_date(2026, 9, 2),
        open=81.0,
        high=84.0,
        low=80.0,
        close=83.10,
        volume=1_000_000,
    )
    bp = _blueprint(outcome=VerdictOutcome(verdict=TribunalVerdict(company=company, verdict="BUY")))
    assert bp.market_price == D("83.10")  # el último, no el primero


@pytest.mark.django_db
def test_market_price_none_without_prices(admin_client: Client) -> None:
    company = _company("NOPX")
    bp = _blueprint(outcome=VerdictOutcome(verdict=TribunalVerdict(company=company, verdict="BUY")))
    assert bp.market_price is None
    assert bp.gap_to_entry_pct is None


@pytest.mark.django_db
def test_gap_to_entry_negative_when_market_above_limit(admin_client: Client) -> None:
    from datetime import date as _date

    from apps.market.models import DailyPrice

    company = _company("GAP1")
    DailyPrice.objects.create(
        company=company,
        trade_date=_date(2026, 9, 2),
        open=80.0,
        high=83.0,
        low=79.0,
        close=82.36,
        volume=1_000_000,
    )
    bp = _blueprint(
        outcome=VerdictOutcome(verdict=TribunalVerdict(company=company, verdict="BUY")),
        status=TradeBlueprint.Status.RESTING,
        entry_price=D("40.0000"),
        limit_price=D("40.0000"),
    )
    # (40.00 - 82.36) / 82.36 x 100 = -51.4%: el precio debe CAER 51.4% para comprar
    assert bp.gap_to_entry_pct == D("-51.4")


@pytest.mark.django_db
def test_gap_to_entry_positive_when_market_below_limit(admin_client: Client) -> None:
    from datetime import date as _date

    from apps.market.models import DailyPrice

    company = _company("GAP2")
    DailyPrice.objects.create(
        company=company,
        trade_date=_date(2026, 9, 2),
        open=80.0,
        high=83.0,
        low=79.0,
        close=82.36,
        volume=1_000_000,
    )
    bp = _blueprint(
        outcome=VerdictOutcome(verdict=TribunalVerdict(company=company, verdict="BUY")),
        status=TradeBlueprint.Status.GENERATED,
        entry_price=D("83.00"),
        limit_price=D("83.00"),
    )
    assert bp.gap_to_entry_pct == D("0.8")  # el mercado ya cotiza bajo la entrada
