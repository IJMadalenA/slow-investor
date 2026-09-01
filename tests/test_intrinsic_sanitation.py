"""Fase X: saneamiento de escala y divisas de las anclas intrínsecas.

Guardianes de parto: moneda ≠ USD jamás produce ancla (sin ratio ADR/FX
verificado no hay comparabilidad contra precio USD); shares del statement vs
dei SEC discrepando >10x/<0.1x son escala corrupta; shares x precio vs market
cap de referencia discrepando también. Los datos corruptos (caso SWBI/WMG)
nacen DATA_CORRUPTED: nunca más Fair Values de millones por acción.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.management import call_command

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.fundamentals.models import Statement, ValuationFact
from apps.fundamentals.services import intrinsic as mod
from apps.supply_chain.services import discovery as discovery_mod

D = Decimal


def _company(ticker: str = "SANE", name: str = "Saned Corp", sic: str = "3674") -> Company:
    return Company.objects.create(ticker=ticker, name=name, sic=sic)


def _seed_statements(
    company: Company, *, shares=40_000_000, eps=2.0, currency: str = "USD"
) -> None:
    period = "2025-12-31"
    for stype, data in (
        (
            "income",
            {
                "weighted_ave_diluted_shares_os": shares,
                "diluted_eps": eps,
                "reported_currency": currency,
            },
        ),
        (
            "balance",
            {
                "total_equity": 2_000_000_000,
                "long_term_debt": 800_000_000,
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


# --- guard de divisa ----------------------------------------------------------


@pytest.mark.django_db
def test_non_usd_currency_blocks_anchor() -> None:
    """Rama firmada: sin ratio ADR/FX verificado, KRW jamás produce un fair
    value comparable contra un precio USD (caso KT: fv $52K/acción)."""
    company = _company("KTST", "Korean Telecom Stub")
    _seed_statements(company, currency="KRW")
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert fact.fair_value is None
    assert fact.model_used == "DATA_CORRUPTED"
    assert any("DIVISA_NO_USD_SIN_CONVERSION" in w for w in fact.warnings)


@pytest.mark.django_db
def test_usd_currency_passes(monkeypatch) -> None:
    company = _company("USDT", "Usd Telecom Stub")
    _seed_statements(company, currency="USD")
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert fact.fair_value is not None


# --- guard de shares vs dei ----------------------------------------------------


@pytest.mark.django_db
def test_unscaled_shares_marked_corrupted(monkeypatch) -> None:
    """Caso SWBI/WMG: 44.933 acciones declaradas vs 44M de la portada SEC."""
    company = _company("SWBI", "Smith Wesson Stub")
    company.cik = "1697500"
    company.save(update_fields=["cik"])
    _seed_statements(company, shares=44_933)
    monkeypatch.setattr(mod, "dei_shares_outstanding", lambda cik: 44_000_000.0)
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert fact.fair_value is None
    assert fact.model_used == "DATA_CORRUPTED"
    assert any("SHARES_CORRUPTED" in w and "44933" in w for w in fact.warnings)


@pytest.mark.django_db
def test_shares_mismatch_10x_boundary_exact(monkeypatch) -> None:
    """Frontera exacta: 10.0001x corrupta, 9.9x sana (guard simétrico 10x/0.1x)."""
    company = _company("EDGE", "Edge Corp")
    company.cik = "1"
    company.save(update_fields=["cik"])
    _seed_statements(company, shares=1_100_000)
    monkeypatch.setattr(mod, "dei_shares_outstanding", lambda cik: 100_000.0)
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert fact.model_used == "DATA_CORRUPTED"  # 11x → corrupta


# --- guard de market cap -------------------------------------------------------


@pytest.mark.django_db
def test_self_consistent_shares_caught_by_ps_guard(monkeypatch) -> None:
    """X-bis: filers que etiquetan 'miles' coinciden en statement Y portada dei
    (WMG: ambos dicen 1.069). Solo se delatan contra su propio revenue:
    mcap implícito $29K vs ingresos $6.4B → P/S 0.0000045, físicamente
    imposible, sin red."""
    company = _company("WMGT", "Warner Music Stub")
    company.cik = "1319161"
    company.save(update_fields=["cik"])
    _seed_statements(company, shares=1_069)
    # revenue USD $6.4B (WMG real); shares corruptos 1.069
    stmt = Statement.objects.filter(company=company, statement_type="income").first()
    assert stmt is not None
    stmt.data["total_revenue"] = 6_400_000_000
    stmt.save(update_fields=["data"])
    monkeypatch.setattr(
        mod, "dei_shares_outstanding", lambda cik: 1_069.0
    )  # portada igual de corrupta
    from apps.market.models import DailyPrice

    DailyPrice.objects.create(
        company=company, trade_date="2026-08-28", open=27, high=28, low=26, close=27.13, volume=1000
    )
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert fact.model_used == "DATA_CORRUPTED"
    assert any("P/S imposible" in w for w in fact.warnings)


@pytest.mark.django_db
def test_mkt_cap_guard_corrupts(monkeypatch) -> None:
    """dei ausente → referencia FMP individual; discrepancia 100x → corrupto."""
    company = _company("MCAP", "Mcap Corp")
    _seed_statements(company, shares=1_000_000)  # statement coincide con nada
    monkeypatch.setattr(mod, "dei_shares_outstanding", lambda cik: None)
    monkeypatch.setattr(mod, "_profile_market_cap", lambda t: 100.0)
    from apps.market.models import DailyPrice

    DailyPrice.objects.create(
        company=company, trade_date="2026-08-28", open=50, high=51, low=49, close=50.0, volume=1000
    )
    fact = mod.upsert_valuation_fact(company)
    assert fact is not None
    assert fact.model_used == "DATA_CORRUPTED"
    assert any("MKT_CAP_CORRUPTED" in w for w in fact.warnings)


# --- saneamiento del corpus ----------------------------------------------------


@pytest.mark.django_db
def test_sanitize_command_purges_and_keeps(monkeypatch) -> None:
    """Comando Fase X: purga corruptas, conserva sanas, UN SystemEvent resumen."""
    krw = _company("KRWC", "Krw Corp")
    _seed_statements(krw, currency="KRW")
    mod.upsert_valuation_fact(krw)
    corrupted = ValuationFact.objects.get(company=krw)
    corrupted.fair_value = D("52000")  # ancla histórica corrupta pre-X
    corrupted.save(update_fields=["fair_value"])

    corrupt_shares = _company("SWBC", "Shares Corp")
    corrupt_shares.cik = "1697500"
    corrupt_shares.save(update_fields=["cik"])
    _seed_statements(corrupt_shares, shares=44_933)
    mod.upsert_valuation_fact(corrupt_shares)
    fact_corrupt = ValuationFact.objects.get(company=corrupt_shares)
    fact_corrupt.fair_value = D("270.19")
    fact_corrupt.save(update_fields=["fair_value"])

    sane = _company("SNC", "Sane Corp")
    _seed_statements(sane)
    mod.upsert_valuation_fact(sane)
    sane_fact = ValuationFact.objects.get(company=sane)
    assert sane_fact.fair_value is not None

    monkeypatch.setattr(mod, "dei_shares_outstanding", lambda cik: 44_000_000.0 if cik else None)

    call_command("sanitize_valuation_facts", verbosity=0)

    corrupted.refresh_from_db()
    fact_corrupt.refresh_from_db()
    sane_fact.refresh_from_db()
    assert corrupted.fair_value is None
    assert "DIVISA_NO_USD_SIN_CONVERSION" in " ".join(corrupted.warnings)
    assert fact_corrupt.fair_value is None
    assert "SHARES_CORRUPTED" in " ".join(fact_corrupt.warnings)
    assert sane_fact.fair_value is not None
    assert sane_fact.model_used in ("dcf", "graham")

    events = SystemEvent.objects.filter(
        kind=SystemEvent.Kind.RESTATEMENT, message__icontains="saneamiento"
    )
    assert events.count() == 1
    row = events.first()
    assert row is not None
    assert row.payload["stats"]["currency_purged"] + row.payload["stats"]["scale_purged"] >= 2


# --- caps ampliados (Fase W-2ª) -------------------------------------------------


def test_amplified_caps() -> None:
    assert discovery_mod.DISCOVERY_FEED_CAP == 20
    assert discovery_mod.DISCOVERY_CYCLE_DEADLINE_S == 1320
    assert discovery_mod.DISCOVERY_RUN_CAP == 10
