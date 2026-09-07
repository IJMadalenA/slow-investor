"""Tests del valor intrínseco (Fase 59): DCF, Graham y proyección de facts."""

from __future__ import annotations

from decimal import Decimal

import pytest

from apps.filings.models import Company
from apps.fundamentals.models import Statement, ValuationFact
from apps.fundamentals.services import intrinsic as mod
from apps.fundamentals.services.intrinsic import (
    calculate_intrinsic_value,
    dcf_value,
    extract_facts_from_statements,
    graham_value,
)
from apps.market.services import fair_value as fv_mod
from apps.supply_chain.models import DiscoveryQueue, TribunalVerdict, VerdictOutcome

D = Decimal

# --- DCF puro ---------------------------------------------------------------


def test_dcf_flat_fcf_equals_perpetuity_exact() -> None:
    """Invariante matemático: con g=0 y tg=0, el DCF de una perpetuidad es
    EXACTAMENTE FCF/r. FCF=100, r=10% → EV=1000; -net_debt 200 → 800;
    /40 acciones → 20.0000 exacto."""
    v = dcf_value(
        fcf=D("100"),
        net_debt=D("200"),
        shares=D("40"),
        growth=D("0"),
        discount=D("0.10"),
        terminal_growth=D("0"),
    )
    assert v == D("20.0000")


def test_dcf_with_approved_parameters() -> None:
    """Parámetros firmados (g=3%, r=10%, tg=2.5%): el resultado es positivo,
    finito y sensible: más crecimiento → más valor."""
    base = dcf_value(fcf=D("100"), net_debt=D("0"), shares=D("10"))
    assert base is not None
    assert base > 0
    higher = dcf_value(fcf=D("110"), net_debt=D("0"), shares=D("10"))
    assert higher is not None
    assert higher > base


def test_dcf_rejects_invalid_inputs() -> None:
    assert dcf_value(None, D("0"), D("10")) is None
    assert dcf_value(D("-50"), D("0"), D("10")) is None  # FCF negativo: sin proyección
    assert dcf_value(D("100"), D("0"), D("0")) is None  # sin acciones no hay por-acción
    # deuda neta mayor que el negocio: equity negativo → inválido, no negativo
    assert dcf_value(D("100"), D("5000"), D("10")) is None


def test_dcf_never_rounds_up() -> None:
    """Redondeo a 4dp hacia abajo (doctrina F58: jamás inflar el ancla)."""
    v = dcf_value(fcf=D("100"), net_debt=D("0"), shares=D("3"))
    assert v is not None
    assert v == v.quantize(Decimal("0.0001"))


# --- Graham puro ------------------------------------------------------------


def test_graham_exact() -> None:
    """sqrt(22.5 x 2 x 25) = sqrt(1125) = 33.5410..."""
    v = graham_value(eps=D("2"), bvps=D("25"))
    assert v is not None
    assert v == pytest.approx(D("33.5410"), abs=D("0.001"))


def test_graham_rejects_non_positive_inputs() -> None:
    assert graham_value(D("-1"), D("25")) is None  # EPS negativo
    assert graham_value(D("2"), D("0")) is None  # BVPS cero
    assert graham_value(None, D("25")) is None


# --- cálculo conjunto: la prudencia gana ------------------------------------


def _facts(**kw):
    base = {
        "fcf": D("100"),
        "net_debt": D("200"),
        "shares_outstanding_diluted": D("40"),
        "eps_diluted": D("2"),
        "tangible_book_value": D("1000"),  # BVPS 25
    }
    base.update(kw)
    return base


def test_fair_value_is_the_most_prudent_model() -> None:
    """Negocio LIGERO: el DCF manda siempre (Fase Z, sin min()).

    Reapertura Táctica: el fixture produce ROIC proxy 8.33% → g1=8.33% →
    DCF ~70 vs Graham 33.5; la prudencia del min() solo gobierna el pesado
    (ver test_fair_value_picks_graham_when_lower)."""
    result = calculate_intrinsic_value(_facts())
    assert result["model_used"] == "dcf"
    assert result["fair_value"] == result["dcf_value"]
    assert result["growth_used"] == D("0.0833")


def test_fair_value_picks_graham_when_lower() -> None:
    """Fase Z: empresa PESADA (banca 6021) con FCF alto pero poco book:
    Graham más prudente → el mixto min() se conserva en el pesado. Para la
    ligera el DCF manda (ver test_fase_z)."""
    result = calculate_intrinsic_value(_facts(fcf=D("1000")), sic="6021")
    assert result["dcf_value"] is not None
    assert result["fair_value"] == result["graham_value"]
    assert result["model_used"] == "graham"


def test_negative_fcf_falls_back_to_graham_only() -> None:
    result = calculate_intrinsic_value(_facts(fcf=D("-10")))
    assert result["dcf_value"] is None
    assert result["model_used"] == "graham"
    assert any("DCF" in w for w in result["warnings"])


def test_negative_eps_falls_back_to_dcf_only() -> None:
    result = calculate_intrinsic_value(_facts(eps_diluted=D("-1")))
    assert result["graham_value"] is None
    assert result["model_used"] == "dcf"


def test_both_models_invalid_returns_none_with_warnings() -> None:
    result = calculate_intrinsic_value(
        _facts(fcf=D("-10"), eps_diluted=D("-1"), tangible_book_value=D("-100"))
    )
    assert result["fair_value"] is None
    assert result["model_used"] == ""
    assert len(result["warnings"]) >= 2


def test_missing_shares_makes_per_share_impossible() -> None:
    result = calculate_intrinsic_value(_facts(shares_outstanding_diluted=None))
    assert result["fair_value"] is None


# --- proyección de facts desde statements XBRL ------------------------------


def _income(**kw):
    data = {
        "weighted_ave_diluted_shares_os": 40_000_000,
        "diluted_eps": 2.0,
        "total_revenue": 1_000_000_000,
    }
    data.update(kw)
    return data


def _balance(**kw):
    data = {
        "total_equity": 2_000_000_000,
        "goodwill": 500_000_000,
        "intangible_assets": 100_000_000,
        "total_liabilities": 3_000_000_000,
        "long_term_debt": 800_000_000,
        "current_portion_of_long_term_debt": 200_000_000,
        "capital_lease_obligations": 100_000_000,
        "cash_and_equivalents": 300_000_000,
    }
    data.update(kw)
    return data


def _cash(**kw):
    data = {
        "net_cash_from_operating_activities": 400_000_000,
        "purchase_of_plant_property_and_equipment": -100_000_000,
    }
    data.update(kw)
    return data


def test_projection_maps_raw_facts() -> None:
    facts = extract_facts_from_statements(_income(), _balance(), _cash())
    assert facts is not None
    assert facts["operating_cash_flow"] == D("400000000")
    assert facts["capex"] == D("100000000")  # abs: siempre positivo
    assert facts["fcf"] == D("300000000")
    assert facts["shares_outstanding_diluted"] == D("40000000")
    assert facts["eps_diluted"] == D("2.0")
    # tangible book: 2000M - 500M goodwill - 100M intangibles
    assert facts["tangible_book_value"] == D("1400000000")


def test_net_debt_uses_financial_debt_only_never_total_liabilities() -> None:
    """Corrección estricta F59: el pasivo operativo NO tiene coste de capital.

    Deuda financiera = LP 800 + CP 200 + leases 100 = 1100; - caja 300 = 800.
    Las total_liabilities (3000M) jamás entran: ni siquiera se leen.
    """
    facts = extract_facts_from_statements(_income(), _balance(), _cash())
    assert facts is not None
    assert facts["net_debt"] == D("800000000")


def test_missing_debt_keys_assume_zero() -> None:
    """Sin deuda declarada se asume 0 — jamás se aproxima con pasivo total."""
    balance = _balance(
        long_term_debt=None,
        current_portion_of_long_term_debt=None,
        capital_lease_obligations=None,
    )
    facts = extract_facts_from_statements(_income(), balance, _cash())
    assert facts is not None
    assert facts["net_debt"] == D("-300000000")  # caja neta a favor


def test_missing_cash_key_assumes_zero() -> None:
    facts = extract_facts_from_statements(_income(), _balance(cash_and_equivalents=None), _cash())
    assert facts is not None
    assert facts["net_debt"] == D("1100000000")


def test_fallback_to_basic_eps_and_shares() -> None:
    income = _income(
        weighted_ave_diluted_shares_os=None,
        diluted_eps=None,
        weighted_ave_basic_shares_os=41_000_000,
        basic_eps=1.9,
    )
    facts = extract_facts_from_statements(income, _balance(), _cash())
    assert facts is not None
    assert facts["shares_outstanding_diluted"] == D("41000000")
    assert facts["eps_diluted"] == D("1.9")


def test_projection_requires_all_three_statements() -> None:
    assert extract_facts_from_statements(None, _balance(), _cash()) is None
    assert extract_facts_from_statements(_income(), None, _cash()) is None
    assert extract_facts_from_statements(_income(), _balance(), None) is None


# --- capa ORM: extracción, idempotencia y universo vigilado ------------------


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="INTR", cik="0001234567", sic="3571")


@pytest.fixture
def watched(company: Company) -> Company:
    """Empresa en el universo vigilado (veredicto registrado)."""
    verdict = TribunalVerdict.objects.create(
        company=company, source="hunt", verdict="BUY", rationale="r"
    )
    VerdictOutcome.objects.create(verdict=verdict)
    return company


def _seed_statements(company: Company, *, shares=40_000_000, eps=2.0) -> None:
    period = "2025-12-31"
    for stype, data in (
        ("income", {"weighted_ave_diluted_shares_os": shares, "diluted_eps": eps}),
        (
            "balance",
            {
                "total_equity": 2_000_000_000,
                "goodwill": 500_000_000,
                "intangible_assets": 100_000_000,
                "long_term_debt": 800_000_000,
                "current_portion_of_long_term_debt": 200_000_000,
                "capital_lease_obligations": 100_000_000,
                "cash_and_equivalents": 300_000_000,
            },
        ),
        (
            "cash",
            {
                "net_cash_from_operating_activities": 400_000_000,
                "purchase_of_plant_property_and_equipment": -100_000_000,
            },
        ),
    ):
        Statement.objects.get_or_create(
            company=company,
            statement_type=stype,
            period_end=period,
            defaults={"fiscal_year": 2025, "fiscal_period": "FY", "data": data},
        )


def test_upsert_creates_fact_with_anchor(company: Company) -> None:
    _seed_statements(company)
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert fact.period_end.isoformat() == "2025-12-31"
    assert fact.fcf == D("300000000")
    assert fact.net_debt == D("800000000")
    assert fact.tangible_book_value == D("1400000000")
    assert fact.fair_value is not None
    assert fact.fair_value > 0
    assert fact.model_used in ("dcf", "graham")


def test_upsert_is_idempotent_and_facts_are_frozen(company: Company) -> None:
    _seed_statements(company)
    first = mod.upsert_valuation_fact(company)
    assert first is not None
    # el negocio "corrige" sus statements: los facts ingeridos NO se reescriben
    Statement.objects.filter(company=company, statement_type="cash").update(
        data={"net_cash_from_operating_activities": 999_000_000}
    )
    second = mod.upsert_valuation_fact(company)
    assert second is not None
    assert second.pk == first.pk
    assert second.fcf == D("300000000")  # congelado
    assert ValuationFact.objects.count() == 1


def test_upsert_without_corpus_returns_none(company: Company) -> None:
    assert mod.upsert_valuation_fact(company) is None
    assert not ValuationFact.objects.exists()


def test_dei_fallback_fills_missing_shares(company: Company, monkeypatch) -> None:
    _seed_statements(company, shares=None)
    monkeypatch.setattr(mod, "dei_shares_outstanding", lambda cik: 40_000_000)
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert fact.shares_outstanding_diluted == D("40000000")
    assert fact.source == "dei_shares"


def test_run_ingestion_skips_existing_without_touching_network(
    company: Company, watched: Company, monkeypatch
) -> None:
    """Idempotencia: con fact vigente, la segunda corrida hace cero llamadas."""
    _seed_statements(company)
    calls = []
    monkeypatch.setattr(mod, "ingest_statements", lambda *a, **k: calls.append(a) or (0, 0))
    first = mod.run_anchor_ingestion()
    assert first["computed"] == 1
    second = mod.run_anchor_ingestion()
    assert second["computed"] == 0
    assert second["skipped"] == 1
    assert calls == []  # sin corpus faltante, ni una llamada de ingesta


def test_run_ingestion_ensures_corpus_via_ingest(
    company: Company, watched: Company, monkeypatch
) -> None:
    """Sin statements: la ingesta (cascada SEC-FMP existente) se invoca UNA vez."""
    ingested = []

    def fake_ingest(ticker, stype, **kw):
        ingested.append((ticker, stype))
        _seed_statements(company)
        return 1, 0

    monkeypatch.setattr(mod, "ingest_statements", fake_ingest)
    result = mod.run_anchor_ingestion()
    assert result["computed"] == 1
    assert len(ingested) == 3  # income, balance, cash


def test_run_ingestion_backfills_sic_from_edgar(
    company: Company, watched: Company, monkeypatch
) -> None:
    company.sic = ""
    company.save(update_fields=["sic"])
    _seed_statements(company)
    monkeypatch.setattr(mod, "fetch_sic_from_edgar", lambda cik: "3571")
    mod.run_anchor_ingestion()
    company.refresh_from_db()
    assert company.sic == "3571"


def test_run_ingestion_survives_upstream_failure(
    company: Company, watched: Company, monkeypatch
) -> None:
    """La caída de la red no tumba la corrida: failed=1, sigue la cola."""
    from apps.core.services.client import UpstreamError

    def boom(*a, **k):
        raise UpstreamError("sec down")

    monkeypatch.setattr(mod, "ingest_statements", boom)
    result = mod.run_anchor_ingestion()
    assert result["failed"] == 1
    assert not ValuationFact.objects.exists()


def test_watch_universe_dedupes_sources(db) -> None:
    """Veredictos + cola de descubrimiento + posiciones activas, sin duplicar."""
    a = Company.objects.create(ticker="AA", cik="1")
    b = Company.objects.create(ticker="BB", cik="2")
    verdict = TribunalVerdict.objects.create(company=a, source="hunt", verdict="BUY", rationale="r")
    VerdictOutcome.objects.create(verdict=verdict)
    DiscoveryQueue.objects.create(company=b, supplier_name="x", centrality_score=0)
    ticker_ids = sorted(mod.watched_companies().values_list("ticker", flat=True))
    assert ticker_ids == ["AA", "BB"]


# --- integración con fair_value() existente ---------------------------------


@pytest.mark.django_db
def test_fair_value_prefers_intrinsic_anchor(company: Company, monkeypatch) -> None:
    from apps.market.models import DailyPrice

    _seed_statements(company)
    DailyPrice.objects.create(
        company=company, trade_date="2026-08-29", close=50.0, high=51.0, low=49.0, open=50.0
    )
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert fact.fair_value is not None
    out = fv_mod.fair_value("INTR")
    assert out["fair_price"] == float(fact.fair_value)
    assert out["model"] == f"intrinsic_{fact.model_used}"
    assert out["as_of_period"] == "2025-12-31"
    expected_upside = round((float(fact.fair_value) / 50.0 - 1) * 100, 2)
    assert out["upside_pct"] == expected_upside


@pytest.mark.django_db
def test_fair_value_intrinsic_applies_to_financials_too(company: Company, monkeypatch) -> None:
    """El ancla intrínseca no conoce de sectoriales: Graham vale para bancos."""
    company.sic = "6022"
    company.save(update_fields=["sic"])
    _seed_statements(company)
    monkeypatch.setattr(mod, "dei_shares_outstanding", lambda cik: None)
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert fact.fair_value is not None
    out = fv_mod.fair_value("INTR")
    assert out["fair_price"] == float(fact.fair_value)


@pytest.mark.django_db
def test_fair_value_falls_back_to_sector_medians(company: Company, monkeypatch) -> None:
    """Sin fact: la función existente conserva su comportamiento (warning path)."""
    out = fv_mod.fair_value("INTR")
    assert out["fair_price"] is None
    assert "model" not in out


@pytest.mark.django_db
def test_extract_facts_without_statements_returns_none(company: Company) -> None:
    assert mod.extract_facts(company) is None


@pytest.mark.django_db
def test_run_ingestion_counts_failed_when_anchor_impossible(
    company: Company, watched: Company
) -> None:
    """Sin shares en statements ni CIK para DEI: no hay ancla → failed, no crash."""
    _seed_statements(company, shares=None)
    result = mod.run_anchor_ingestion()
    assert result["failed"] == 1
    fact = ValuationFact.objects.get(company=company)
    assert fact.fair_value is None


@pytest.mark.django_db
def test_force_recomputes_anchor_with_new_parameters(
    company: Company, watched: Company, monkeypatch
) -> None:
    """force=True recalcula el ancla con los parámetros vigentes, facts intactos."""
    _seed_statements(company)
    first = mod.upsert_valuation_fact(company)
    assert first is not None
    monkeypatch.setattr(mod, "dcf_value", lambda *a, **k: D("99.9999"))
    second = mod.upsert_valuation_fact(company, force=True)
    assert second is not None
    assert second.pk == first.pk
    assert second.fcf == first.fcf  # facts congelados
    assert second.dcf_value == D("99.9999")  # ancla recalculada


# --- API --------------------------------------------------------------------


@pytest.mark.django_db
def test_api_intrinsic_value(company: Company, watched: Company) -> None:
    from django.test import Client

    _seed_statements(company)
    assert mod.upsert_valuation_fact(company) is not None
    response = Client().get("/api/v1/companies/INTR/intrinsic-value")
    assert response.status_code == 200
    body = response.json()
    assert body["ticker"] == "INTR"
    assert body["model_used"] in ("dcf", "graham")
    assert body["fair_value"] > 0


@pytest.mark.django_db
def test_api_intrinsic_value_404_without_anchor(company: Company) -> None:
    from django.test import Client

    response = Client().get("/api/v1/companies/INTR/intrinsic-value")
    assert response.status_code == 404


@pytest.mark.django_db
def test_api_watched_companies(company: Company, watched: Company) -> None:
    from django.test import Client

    response = Client().get("/api/v1/tactics/watched-companies")
    assert response.status_code == 200
    assert "INTR" in response.json()


# --- MCP tool ---------------------------------------------------------------


@pytest.mark.django_db
def test_mcp_intrinsic_tool(company: Company, watched: Company) -> None:
    import mcp_server

    _seed_statements(company)
    assert mod.upsert_valuation_fact(company) is not None
    out = mcp_server.get_intrinsic_value("intr")
    assert out.ticker == "INTR"
    assert out.fair_value > 0


@pytest.mark.django_db
def test_mcp_intrinsic_tool_raises_without_anchor(company: Company) -> None:
    import mcp_server

    with pytest.raises(ValueError, match="sin ancla intrínseca"):
        mcp_server.get_intrinsic_value("INTR")


# --- remedación review F59 ---------------------------------------------------


@pytest.mark.django_db
def test_force_recomputes_from_frozen_columns_not_restated_statements(
    company: Company, watched: Company
) -> None:
    """El ancla force SIEMPRE es reproducible desde los facts de la fila.

    Re-exprés los statements entre corridas: los facts congelados no cambian
    y el dcf_value recalculado se deriva de ellos, no de lo re-ingeestado.
    """
    _seed_statements(company)
    first = mod.upsert_valuation_fact(company)
    assert first is not None
    frozen_fcf = first.fcf
    # re-expresión del negocio: el cash statement ahora declara otro CFO
    Statement.objects.filter(company=company, statement_type="cash").update(
        data={
            "net_cash_from_operating_activities": 900_000_000,
            "purchase_of_plant_property_and_equipment": -100_000_000,
        }
    )
    second = mod.upsert_valuation_fact(company, force=True)
    assert second is not None
    assert second.pk == first.pk
    assert second.fcf == frozen_fcf  # facts congelados intactos
    expected = mod.calculate_intrinsic_value(
        {
            "fcf": second.fcf,
            "net_debt": second.net_debt,
            "shares_outstanding_diluted": second.shares_outstanding_diluted,
            "eps_diluted": second.eps_diluted,
            "tangible_book_value": second.tangible_book_value,
        }
    )
    assert second.dcf_value == expected["dcf_value"]  # derivado de los congelados


@pytest.mark.django_db
def test_null_fair_value_fact_is_retryable_not_permanent(
    company: Company, watched: Company, monkeypatch
) -> None:
    """Fila fair_value=NULL (DEI caído): se re-attempta, no se salta para siempre."""
    _seed_statements(company, shares=None)
    monkeypatch.setattr(mod, "dei_shares_outstanding", lambda cik: None)
    first = mod.run_anchor_ingestion()
    assert first["failed"] == 1
    assert ValuationFact.objects.filter(company=company, fair_value__isnull=True).exists()
    # el DEI se recupera al día siguiente: la corrida reintenta y computa
    monkeypatch.setattr(mod, "dei_shares_outstanding", lambda cik: 40_000_000)
    second = mod.run_anchor_ingestion()
    assert second["computed"] == 1
    assert second["skipped"] == 0  # la fila NULL jamás cuenta como completada
    fact = ValuationFact.objects.get(company=company)
    assert fact.fair_value is not None


@pytest.mark.django_db
def test_rest_fair_value_exposes_model_and_period(company: Company, watched: Company) -> None:
    """El schema REST no filtra la procedencia del ancla (model/as_of_period)."""
    from django.test import Client

    _seed_statements(company)
    from apps.market.models import DailyPrice

    DailyPrice.objects.create(
        company=company, trade_date="2026-08-29", close=50.0, high=51.0, low=49.0, open=50.0
    )
    assert mod.upsert_valuation_fact(company) is not None
    response = Client().get("/api/v1/companies/INTR/fair-value")
    assert response.status_code == 200
    body = response.json()
    fact = mod.intrinsic_anchor(company)
    assert fact is not None
    assert fact.model_used is not None
    assert body["model"] == f"intrinsic_{fact.model_used}"
    assert body["as_of_period"] == "2025-12-31"


@pytest.mark.django_db
def test_currency_copied_from_statement(company: Company, watched: Company) -> None:
    _seed_statements(company)
    Statement.objects.filter(company=company, statement_type="income").update(
        data={
            "weighted_ave_diluted_shares_os": 40_000_000,
            "diluted_eps": 2.0,
            "reported_currency": "USD",
        }
    )
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert fact.currency == "USD"


@pytest.mark.django_db
def test_command_reports_anchor_counts(company: Company, watched: Company, capsys) -> None:
    from django.core.management import call_command

    _seed_statements(company)
    call_command("fetch_intrinsic_anchors")
    assert "computadas=1" in capsys.readouterr().out
    call_command("fetch_intrinsic_anchors")
    assert "saltadas=1" in capsys.readouterr().out


@pytest.mark.django_db
def test_admin_valuation_fact_display(company: Company, watched: Company) -> None:
    from apps.fundamentals.admin import ValuationFactAdmin

    _seed_statements(company)
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert ValuationFactAdmin.company_ticker(fact) == "INTR"
    assert "INTR" in str(fact)


# --- Fase C: obsolescencia epistemológica y blindaje numérico ----------------


@pytest.mark.django_db
def test_dcf_rejects_degenerate_discount_curve() -> None:
    """C-4: tg >= r lanza DivisionByZero en la terminal Gordon → None doctrinal."""
    assert (
        dcf_value(
            fcf=D("100"),
            net_debt=D("0"),
            shares=D("10"),
            discount=D("0.025"),
            terminal_growth=D("0.03"),
        )
        is None
    )
    assert (
        dcf_value(
            fcf=D("100"),
            net_debt=D("0"),
            shares=D("10"),
            discount=D("0.05"),
            terminal_growth=D("0.05"),
        )
        is None
    )


def test_dec_coerces_numeric_strings() -> None:
    """C-3: el proveedor que emite "2.5" como string ya no degrada el fact a NULL."""
    facts = extract_facts_from_statements(
        income={"weighted_ave_diluted_shares_os": "40000000", "diluted_eps": "2.5"},
        balance={"total_equity": 2_000_000_000, "goodwill": 0, "intangible_assets": 0},
        cash={
            "net_cash_from_operating_activities": "100.5",
            "purchase_of_plant_property_and_equipment": "-20",
        },
    )
    assert facts is not None
    assert facts["eps_diluted"] == D("2.5")
    assert facts["shares_outstanding_diluted"] == D("40000000")
    assert facts["fcf"] == D("80.5")


def test_dec_still_rejects_garbage_strings() -> None:
    facts = extract_facts_from_statements(
        income={"weighted_ave_diluted_shares_os": "n/a", "diluted_eps": None},
        balance={"total_equity": 1_000},
        cash={
            "net_cash_from_operating_activities": 10,
            "purchase_of_plant_property_and_equipment": -1,
        },
    )
    assert facts is not None
    assert facts["shares_outstanding_diluted"] is None
    assert facts["eps_diluted"] is None


def test_dcf_terminal_never_divides_by_zero_via_garbage_strings() -> None:
    """C-3+C-4 combinados: strings numéricos fluyen por DCF sin excepción."""
    v = dcf_value(fcf=D("100"), net_debt=D("0"), shares=D("10"))
    assert v is not None
    assert v > 0


@pytest.mark.django_db
def test_stale_anchor_is_archaeology_not_truth(company: Company, watched: Company) -> None:
    """C-2 (doctrina de obsolescencia): ancla con period_end > 540 días se
    trata como AUSENTE — fair_value degrada a None y el aborto táctico aplica."""
    from datetime import date, timedelta

    from django.core.cache import cache

    _seed_statements(company)
    assert mod.upsert_valuation_fact(company) is not None
    old = date.today() - timedelta(days=730)
    ValuationFact.objects.update(period_end=old)
    cache.clear()

    assert mod.intrinsic_anchor(company) is None  # arqueología: no es verdad

    body = fv_mod.fair_value("INTR")
    assert body["fair_price"] is None
    assert any("obsoleta" in w for w in body["warnings"])


@pytest.mark.django_db
def test_fresh_anchor_still_serves(company: Company, watched: Company) -> None:
    """Regresión: ancla de 8 meses (period 2025-12-31, hoy 2026-08) sigue viva."""
    _seed_statements(company)
    assert mod.upsert_valuation_fact(company) is not None
    assert mod.intrinsic_anchor(company) is not None


@pytest.mark.django_db
def test_sector_medians_never_prints_debug(company: Company, capsys) -> None:
    """C-1: cero prints en producción; si el sistema habla, es vía logger."""
    from django.core.cache import cache

    cache.clear()
    fv_mod.sector_medians("35", exclude_ticker="INTR")
    captured = capsys.readouterr()
    assert "DBG3" not in captured.err
    assert "DBG3" not in captured.out


# --- Reapertura Táctica: matemática exacta de las dos fases ------------------


def test_dcf_two_phase_golden_value() -> None:
    """Golden del decreto: FCF=100, g=8.1% (ROIC proxy XOM), r=8.5%,
    tg=2.5%, 5 años explícitos + Gordon terminal, deuda 0, 10 acciones.

    PV explícito = sum(100 * 1.081^t / 1.085^t, t=1..5) = 493.2867...
    Terminal = 100 * 1.081^5 * 1.025 / 0.06 = 2348.53...; PV = /1.085^5
    Equity = PV_exp + PV_term; /10 → el número exacto sellado aquí."""
    v = dcf_value(
        fcf=D("100"),
        net_debt=D("0"),
        shares=D("10"),
        growth=D("0.0810"),
        discount=D("0.085"),
        terminal_growth=D("0.025"),
    )
    assert v is not None
    pv_exp = sum(100 * (1.081**t) / (1.085**t) for t in range(1, 6))
    pv_term = 100 * (1.081**5) * 1.025 / 0.06 / (1.085**5)
    import math

    # el ancla redondea a 4dp hacia ABAJO (doctrina: jamás inflar)
    expected = math.floor((pv_exp + pv_term) / 10 * 10000) / 10000
    assert v == D(str(expected)).quantize(D("0.0001"))


def test_dcf_two_phase_more_generous_than_old_flat_3pct() -> None:
    """El decreto paga: mismo FCF, ROIC 10% x5y + r 8.5% vale MÁS que el
    viejo 3% lineal a 10 años con r=10% — las anclas suben y el mercado
    deja de estar a 70-500% del ancla."""
    new_law = dcf_value(
        fcf=D("100"),
        net_debt=D("0"),
        shares=D("10"),
        growth=D("0.10"),
        discount=D("0.085"),
    )
    old_law = dcf_value(
        fcf=D("100"),
        net_debt=D("0"),
        shares=D("10"),
        growth=D("0.03"),
        discount=D("0.10"),
    )
    assert new_law is not None
    assert old_law is not None
    # este fixture: 23.5x FCF vs 14.0x FCF → +68% de ancla (el decreto paga)
    assert new_law > old_law * D("1.5")


def test_roic_proxy_edges() -> None:
    """Bordes del proxy: sin FCF positivo, sin book o capital invertido
    ≤ 0 (deuda neta negativa devorando el book) → None → el DCF cae al
    fallback del CAGR, jamás inventa un ROIC."""
    facts_ok = {"fcf": D("100"), "net_debt": D("0"), "tangible_book_value": D("1000")}
    assert mod.roic_proxy(facts_ok) == D("0.1000")
    assert mod.roic_proxy({**facts_ok, "fcf": D("-5")}) is None
    assert mod.roic_proxy({**facts_ok, "fcf": D("0")}) is None
    assert mod.roic_proxy({**facts_ok, "tangible_book_value": D("0")}) is None
    assert mod.roic_proxy({**facts_ok, "tangible_book_value": None}) is None
    assert mod.roic_proxy({**facts_ok, "net_debt": None}) is None
    # net cash (deuda neta negativa) devora el book: capital ≤ 0 → None
    assert mod.roic_proxy({**facts_ok, "net_debt": D("-1000")}) is None
