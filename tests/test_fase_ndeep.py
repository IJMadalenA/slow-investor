"""Fase N-Deep — Normalización Histórica Total.

La historia rota (splits 10:1 sin ajustar, miles sin escalar) produce CAGRs
rotos y DCFs absurdos. N-Deep retro-ajusta TODA la serie histórica de
statements (con auditoría _pre_ndeep dentro del propio data, doctrina F59)
y alimenta el DCF con el CAGR del FCF limpio, clamp [0%, 50%].

Ontología del ajuste (firmada por el operador):
- Split (factor entero limpio 2..20 vs la referencia de hoy): corrompe
  shares (x f) y EPS (/ f). Los $ absolutos son INVARIANTES al split.
- Escala (miles): el defecto de unidades del proveedor. shares x f y, si
  la serie de $ del periodo delata el MISMO defecto (ratio limpio), los $
  se re-expresan con el mismo factor; si los $ están sanos, solo EPS se
  repara (defecto mixto, como en Fase N).
"""

import sys
from datetime import date
from decimal import Decimal

import pytest
from django.test import Client

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.fundamentals.services.intrinsic import (
    _discount_rate,
    calculate_intrinsic_value,
    fcf_growth_rate,
    upsert_valuation_fact,
)
from apps.fundamentals.services.statements import normalize_statement_history
from apps.market.services import reference_shares as ref_mod
from apps.supply_chain.models import VerdictOutcome
from apps.tactics.models import TradeBlueprint

D = Decimal

pytestmark = pytest.mark.django_db

# capturado en import (antes del autouse del conftest que lo anula)
REAL_REFERENCE_SHARES = ref_mod.reference_shares

YEARS = (2022, 2023, 2024, 2025, 2026)
FCF_LIMPIO = {2022: 10e9, 2023: 12e9, 2024: 15e9, 2025: 20e9, 2026: 25e9}
CAGR_ESPERADO = (25e9 / 10e9) ** (1 / 4) - 1  # 0.2574...
REF_SHARES = 24e9


class _FakeTicker:
    shares = REF_SHARES

    def __init__(self):
        self.info = {"sharesOutstanding": _FakeTicker.shares}


class _FakeYf:
    Ticker = staticmethod(lambda symbol: _FakeTicker())


def _company(ticker: str, sic: str = "7372") -> Company:
    return Company.objects.create(ticker=ticker, name=f"{ticker} Corp", exchange="NASDAQ", sic=sic)


def _serie(
    ticker: str,
    *,
    shares_by_year: dict[int, float],
    eps_by_year: dict[int, float],
    miles_year: int | None = None,
) -> None:
    """Serie FY de 5 anos con FCF real limpio. Si miles_year, ese periodo se
    almacena SUB-ESCALA x1/1000 en $ y shares (statement entero en miles):
    EPS queda invariante porque es ratio de dos cantidades igual de rotas."""
    company = Company.objects.get(ticker=ticker)
    for year in YEARS:
        m = 1_000.0 if year == miles_year else 1.0
        fcf = FCF_LIMPIO[year]
        Statement.objects.create(
            company=company,
            period_end=date(year, 6, 30),
            statement_type="income",
            fiscal_period="FY",
            fiscal_year=year,
            currency="USD",
            data={
                "period_ending": f"{year}-06-30",
                "total_revenue": (fcf + 30e9) / m,
                "net_income": (fcf * 0.6) / m,
                "weighted_ave_diluted_shares_os": shares_by_year[year] / m,
                "weighted_ave_basic_shares_os": shares_by_year[year] / m,
                "diluted_eps": eps_by_year[year],
                "reported_currency": "USD",
            },
        )
        Statement.objects.create(
            company=company,
            period_end=date(year, 6, 30),
            statement_type="balance",
            fiscal_period="FY",
            fiscal_year=year,
            currency="USD",
            data={
                "period_ending": f"{year}-06-30",
                "total_assets": 100e9 / m,
                "total_equity": 50e9 / m,
                "cash_and_equivalents": 10e9 / m,
            },
        )
        Statement.objects.create(
            company=company,
            period_end=date(year, 6, 30),
            statement_type="cash",
            fiscal_period="FY",
            fiscal_year=year,
            currency="USD",
            data={
                "period_ending": f"{year}-06-30",
                "net_cash_from_operating_activities": (fcf + 5e9) / m,
                "purchase_of_plant_property_and_equipment": -5e9 / m,
            },
        )


def _use_real_oracle(monkeypatch, shares: float = REF_SHARES) -> None:
    _FakeTicker.shares = shares
    monkeypatch.setattr(ref_mod, "reference_shares", REAL_REFERENCE_SHARES)
    monkeypatch.setitem(sys.modules, "yfinance", _FakeYf)


# --- N-Deep.1: retro-ajuste de splits ----------------------------------------


@pytest.mark.usefixtures("_no_market_reference")
def test_split_series_retro_adjusts_shares_and_eps_only(admin_client: Client, monkeypatch) -> None:
    """Split 10:1 en 2024: 2022-2023 (shares 2.4B, EPS 4.00) se ajustan a la
    escala de hoy (24B, 0.40); 2024-2026 ya viven en la escala nueva. Los $
    absolutos quedan INTACTOS (invariantes al split)."""
    _company("SPLT")
    _serie(
        "SPLT",
        shares_by_year={2022: 2.4e9, 2023: 2.4e9, 2024: 24e9, 2025: 24e9, 2026: 24e9},
        eps_by_year={2022: 4.0, 2023: 4.5, 2024: 0.55, 2025: 0.7, 2026: 0.9},
    )
    _use_real_oracle(monkeypatch)

    stats = normalize_statement_history("SPLT")

    assert stats["split_adjusted"] == 2
    company = Company.objects.get(ticker="SPLT")
    old_income = Statement.objects.get(
        company=company, statement_type="income", period_end=date(2022, 6, 30)
    )
    assert old_income.data["weighted_ave_diluted_shares_os"] == pytest.approx(24e9)
    assert old_income.data["diluted_eps"] == pytest.approx(0.40)
    # auditoría F59 dentro del propio data
    assert old_income.data["_ndeep_reason"] == "split"
    assert old_income.data["_pre_ndeep"]["weighted_ave_diluted_shares_os"] == 2.4e9
    new_income = Statement.objects.get(
        company=company, statement_type="income", period_end=date(2025, 6, 30)
    )
    assert "_ndeep_reason" not in new_income.data
    # los $ absolutos del cash NO se tocan (invariancia al split)
    old_cash = Statement.objects.get(
        company=company, statement_type="cash", period_end=date(2022, 6, 30)
    )
    assert old_cash.data["net_cash_from_operating_activities"] == pytest.approx(15e9)
    # ledger: un evento por empresa
    assert SystemEvent.objects.filter(company=company, kind=SystemEvent.Kind.RESTATEMENT).exists()


@pytest.mark.usefixtures("_no_market_reference")
def test_normalization_is_idempotent(admin_client: Client, monkeypatch) -> None:
    """Segunda pasada = cero cambios (el marcador _ndeep_factor ampara)."""
    _company("IDEM")
    _serie(
        "IDEM",
        shares_by_year={2022: 2.4e9, 2023: 2.4e9, 2024: 24e9, 2025: 24e9, 2026: 24e9},
        eps_by_year={2022: 4.0, 2023: 4.5, 2024: 0.55, 2025: 0.7, 2026: 0.9},
    )
    _use_real_oracle(monkeypatch)
    normalize_statement_history("IDEM")
    before = {
        (s.statement_type, s.period_end): dict(s.data)
        for s in Statement.objects.filter(company__ticker="IDEM")
    }
    stats = normalize_statement_history("IDEM")
    assert stats["split_adjusted"] == 0
    assert stats["scale_adjusted"] == 0
    after = {
        (s.statement_type, s.period_end): dict(s.data)
        for s in Statement.objects.filter(company__ticker="IDEM")
    }
    assert before == after


# --- N-Deep.1: retro-ajuste de escala (miles) --------------------------------


@pytest.mark.usefixtures("_no_market_reference")
def test_miles_error_series_fixes_dollars(admin_client: Client, monkeypatch) -> None:
    """Statement entero de 2023 en miles (todo /1000): el detector de escala
    re-expresa $ y shares; el EPS (ratio de dos cantidades igual de rotas)
    queda como está. El CAGR del FCF pasa de roto a realista."""
    _company("MILE")
    _serie(
        "MILE",
        shares_by_year=dict.fromkeys(YEARS, REF_SHARES),
        eps_by_year=dict.fromkeys(YEARS, 0.5),
        miles_year=2023,
    )
    _use_real_oracle(monkeypatch)

    stats = normalize_statement_history("MILE")

    assert stats["scale_adjusted"] == 1
    company = Company.objects.get(ticker="MILE")
    bad_income = Statement.objects.get(
        company=company, statement_type="income", period_end=date(2023, 6, 30)
    )
    assert bad_income.data["total_revenue"] == pytest.approx(12e9 + 30e9)
    assert bad_income.data["weighted_ave_diluted_shares_os"] == pytest.approx(REF_SHARES)
    assert bad_income.data["diluted_eps"] == pytest.approx(0.5)
    bad_cash = Statement.objects.get(
        company=company, statement_type="cash", period_end=date(2023, 6, 30)
    )
    assert bad_cash.data["net_cash_from_operating_activities"] == pytest.approx(17e9)
    good_income = Statement.objects.get(
        company=company, statement_type="income", period_end=date(2022, 6, 30)
    )
    assert good_income.data["total_revenue"] == pytest.approx(40e9)


# --- N-Deep.2: CAGR limpio con clamp [0%, 50%] --------------------------------


@pytest.mark.usefixtures("_no_market_reference")
def test_fcf_growth_rate_from_clean_series(admin_client: Client) -> None:
    company = _company("GRW1")
    _serie(
        "GRW1",
        shares_by_year=dict.fromkeys(YEARS, REF_SHARES),
        eps_by_year=dict.fromkeys(YEARS, 0.5),
    )
    growth, note = fcf_growth_rate(company)
    assert growth is not None
    # Reapertura Táctica: el CAGR crudo (25.7%) se clampa al techo del
    # decreto — la señal cruda queda en la nota para la auditoría.
    assert growth == D("0.1000")
    assert "CAGR FCF 4Y = 25.7%" in note
    assert "N-Deep" in note
    assert "clamp [4.5%, 10%] -> 10.0%" in note


@pytest.mark.usefixtures("_no_market_reference")
def test_fcf_growth_rate_short_series_falls_back(admin_client: Client) -> None:
    company = _company("SHORT")
    _serie(
        "SHORT",
        shares_by_year=dict.fromkeys(YEARS, REF_SHARES),
        eps_by_year=dict.fromkeys(YEARS, 0.5),
    )
    Statement.objects.filter(company=company, period_end__year__gte=2024).delete()
    growth, note = fcf_growth_rate(company)
    assert growth is None
    assert "insuficiente" in note


@pytest.mark.usefixtures("_no_market_reference")
def test_fcf_growth_rate_negative_clamps_to_floor(admin_client: Client) -> None:
    company = _company("NEGA")
    for year, fcf in ((2020, 30e9), (2021, 20e9), (2022, 10e9), (2023, 5e9), (2024, 2e9)):
        Statement.objects.create(
            company=company,
            period_end=date(year, 6, 30),
            statement_type="cash",
            fiscal_period="FY",
            fiscal_year=year,
            currency="USD",
            data={
                "net_cash_from_operating_activities": fcf + 5e9,
                "purchase_of_plant_property_and_equipment": -5e9,
            },
        )
    growth, _note = fcf_growth_rate(company)
    # Reapertura Táctica: clamp inferior 4.5% — el CAGR negativo no castiga
    # por debajo del piso del decreto (4-5% para el resto).
    assert growth == D("0.0450")
    assert "clamp [4.5%, 10%]" in _note


@pytest.mark.usefixtures("_no_market_reference")
def test_fcf_growth_rate_caps_at_fifty_pct(admin_client: Client) -> None:
    company = _company("MOON")
    for year, fcf in ((2020, 1e9), (2021, 2e9), (2022, 4e9), (2023, 8e9), (2024, 16e9)):
        Statement.objects.create(
            company=company,
            period_end=date(year, 6, 30),
            statement_type="cash",
            fiscal_period="FY",
            fiscal_year=year,
            currency="USD",
            data={
                "net_cash_from_operating_activities": fcf + 1e9,
                "purchase_of_plant_property_and_equipment": -1e9,
            },
        )
    growth, _note = fcf_growth_rate(company)
    # Reapertura Táctica: techo 10% — proyectar más allá del ROIC de un
    # compounder a 5 años es fantasia.
    assert growth == D("0.1000")
    assert "clamp [4.5%, 10%]" in _note


# --- N-Deep.2: el DCF consume el crecimiento ---------------------------------


def _facts():
    return {
        "fcf": D("25"),
        "net_debt": D("0"),
        "shares_outstanding_diluted": D("1"),
        "eps_diluted": D("2"),
        "tangible_book_value": D("1000"),
    }


def test_calculate_intrinsic_value_roic_proxy_wins_over_cagr() -> None:
    """Reapertura Táctica: el ROIC proxy (FCF/capital) manda sobre el CAGR.

    facts: fcf=25 sobre capital 1000 (deuda 0 + book 1000) → ROIC 2.5% →
    piso del decreto (4.5%). El CAGR explícito se ignora si el ROIC es
    computable."""
    base = calculate_intrinsic_value(_facts(), sic="7372")
    assert base["growth_used"] == D("0.0450")
    assert "ROIC proxy 2.5%" in base["warnings"][0]
    grown = calculate_intrinsic_value(_facts(), sic="7372", growth=D("0.42"))
    assert grown["growth_used"] == D("0.0450")  # el ROIC sigue mandando


def test_calculate_intrinsic_value_cagr_fallback_without_book() -> None:
    """Sin book tangible el capital invertido es incognoscible: el CAGR FCF
    (N-Deep) es el fallback, clamped a [4.5%, 10%]."""
    facts = {"fcf": D("25"), "net_debt": D("0"), "shares_outstanding_diluted": D("1")}
    result = calculate_intrinsic_value(facts, sic="7372", growth=D("0.42"))
    assert result["growth_used"] == D("0.1000")  # 42% clamped al techo
    assert "sin ROIC computable" in result["warnings"][0]


def test_calculate_intrinsic_value_quality_tier_reaches_ceiling() -> None:
    """ROIC proxy ≥ 12% → la fase 1 crece al techo del decreto (10%)."""
    facts = {
        "fcf": D("150"),
        "net_debt": D("0"),
        "shares_outstanding_diluted": D("10"),
        "eps_diluted": D("2"),
        "tangible_book_value": D("1000"),
    }
    result = calculate_intrinsic_value(facts, sic="7372")
    assert result["growth_used"] == D("0.1000")
    assert "ROIC proxy 15.0%" in result["warnings"][0]


def test_discount_rate_tiers_by_market_cap() -> None:
    """Reapertura Táctica: mcap ≥ $10B → r=8.5% (foso demostrado); resto 10%."""
    big = {
        "fcf": D("100"),
        "net_debt": D("0"),
        "shares_outstanding_diluted": D("1000000000"),
    }
    r_big, note_big = _discount_rate(big, D("20"))  # mcap $20B
    assert r_big == D("0.085")
    assert "≥ $10B" in note_big
    small = {"fcf": D("100"), "net_debt": D("0"), "shares_outstanding_diluted": D("1")}
    r_small, note_small = _discount_rate(small, D("20"))  # mcap $20
    assert r_small == D("0.10")
    assert "< $10B" in note_small
    r_unknown, note_unknown = _discount_rate(small, None)
    assert r_unknown == D("0.10")
    assert "incognoscible" in note_unknown


def test_calculate_intrinsic_value_default_is_floor_growth() -> None:
    """Sin ROIC favorable el piso es 4.5% (el viejo 3% dogmático murió)."""
    result = calculate_intrinsic_value(_facts(), sic="7372")
    assert result["growth_used"] == D("0.0450")


# --- extremo a extremo: upsert sobre la serie normalizada --------------------


@pytest.mark.usefixtures("_no_market_reference")
def test_upsert_uses_clean_cagr(admin_client: Client, monkeypatch) -> None:
    """Extremo a extremo: la ancla del negocio ligero nace del CAGR limpio
    (25.7%), no del 3% base — y la nota de auditoría queda en warnings."""
    company = _company("E2E")
    _serie(
        "E2E",
        shares_by_year={2022: 2.4e9, 2023: 2.4e9, 2024: 24e9, 2025: 24e9, 2026: 24e9},
        eps_by_year={2022: 4.0, 2023: 4.5, 2024: 0.55, 2025: 0.7, 2026: 0.9},
    )
    _use_real_oracle(monkeypatch)
    normalize_statement_history("E2E")

    fact = upsert_valuation_fact(company, force=True)

    assert fact is not None
    assert fact.model_used == "dcf"
    assert fact.fair_value == fact.dcf_value
    base = calculate_intrinsic_value(
        {
            "fcf": fact.fcf,
            "net_debt": fact.net_debt,
            "shares_outstanding_diluted": fact.shares_outstanding_diluted,
            "eps_diluted": fact.eps_diluted,
            "tangible_book_value": fact.tangible_book_value,
        },
        sic="7372",
    )
    # Doctrina F59: la derivación desde los facts congelados es REPRODUCIBLE
    # — el ancla de la fila coincide con el recálculo puro (sin precio →
    # mismo r; ROIC proxy manda sobre el CAGR en ambos caminos).
    assert fact.fair_value == base["fair_value"]
    assert any("DCF 2 fases" in w for w in (fact.warnings or []))


@pytest.mark.usefixtures("_no_market_reference")
def test_upsert_short_series_notes_base_growth(admin_client: Client) -> None:
    """Serie insuficiente -> el fallback del decreto (4.5% o ROIC), auditado
    jamás silencioso."""
    company = _company("BASE3")
    _serie(
        "BASE3",
        shares_by_year=dict.fromkeys(YEARS, REF_SHARES),
        eps_by_year=dict.fromkeys(YEARS, 0.5),
    )
    Statement.objects.filter(company=company, period_end__year__gte=2024).delete()
    fact = upsert_valuation_fact(company, force=True)
    assert fact is not None
    assert any("insuficiente" in w for w in (fact.warnings or []))


# --- Fase 73: re-emisión por cambio de equity --------------------------------


def _engine_scenario(monkeypatch, ticker: str):
    """Empresa BUY con fact saneado, 16 precios y equity nominal $3.2K —
    deja el engine listo para su primera corrida; devuelve el outcome."""
    from apps.market.models import DailyPrice
    from apps.supply_chain.services.outcomes import ensure_outcomes
    from apps.supply_chain.services.tribunal import TribunalResult
    from apps.supply_chain.services.verdict_store import record_verdict

    company = _company(ticker)
    _serie(
        ticker,
        shares_by_year=dict.fromkeys(YEARS, REF_SHARES),
        eps_by_year=dict.fromkeys(YEARS, 0.5),
    )
    _use_real_oracle(monkeypatch)
    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base", lambda: (D("3202.10"), "nominal")
    )
    normalize_statement_history(ticker)
    # Reapertura Táctica: precios ANTES del ancla (el tier del descuento lee
    # el market cap = precio x shares) y con cierre por DEBAJO del FV (el DCF
    # de 2 fases con r=8.5% da ~24.2/acción) → la póliza nace RESTING.
    for i in range(16):
        base = 5.0 + i
        DailyPrice.objects.create(
            company=company,
            trade_date=date(2026, 8, 1 + i),
            open=base,
            high=base + 0.5,
            low=base - 0.5,
            close=base + 0.25,
            volume=100_000,
        )
    upsert_valuation_fact(company, force=True)
    record_verdict(
        TribunalResult(
            ticker=ticker,
            quant="t",
            supply="t",
            geopolitical="t",
            devil="t",
            verdict="BUY",
            rationale="eq",
            model="test",
        ),
        source="drill",
    )
    ensure_outcomes()
    return VerdictOutcome.objects.get(verdict__company=company)


def _switch_equity(monkeypatch, equity: D) -> None:
    monkeypatch.setattr("apps.tactics.services.blueprint.equity_base", lambda: (equity, "nominal"))


@pytest.mark.django_db
def test_engine_reemits_blueprint_when_equity_changes(monkeypatch) -> None:
    """Una orden dimensionada para una equity vieja ($3.2K) con cuenta nueva
    ($100K) es una intención obsoleta: el engine la re-emite."""
    from apps.tactics.services.blueprint import run_blueprint_engine

    outcome = _engine_scenario(monkeypatch, "EQCH")
    bp_old = run_blueprint_engine()
    # Reapertura Táctica: la intención nace RESTING (reposo), no GENERATED
    assert bp_old["resting"] >= 1
    first = TradeBlueprint.objects.get(outcome=outcome)
    assert first.equity_value == D("3202.10")
    assert first.order_status is None

    # la equity cambia de era: el engine re-emite
    _switch_equity(monkeypatch, D("100000"))
    stats = run_blueprint_engine()
    assert stats["resting"] >= 1
    second = TradeBlueprint.objects.get(outcome=outcome)
    assert second.equity_value == D("100000")
    assert second.pk != first.pk  # fila nueva, tamaño recalibrado


@pytest.mark.django_db
def test_engine_respects_placed_generated_on_equity_change(monkeypatch) -> None:
    """Póliza ya colocada (order_status no null): congelada, jamás re-emitida."""
    from apps.tactics.services.blueprint import run_blueprint_engine

    outcome = _engine_scenario(monkeypatch, "EQPL")
    run_blueprint_engine()
    placed = TradeBlueprint.objects.get(outcome=outcome)
    placed.order_status = TradeBlueprint.OrderStatus.PLACED
    placed.save(update_fields=["order_status"])

    _switch_equity(monkeypatch, D("100000"))
    stats = run_blueprint_engine()
    assert stats["skipped"] >= 1
    assert TradeBlueprint.objects.get(outcome=outcome).pk == placed.pk
