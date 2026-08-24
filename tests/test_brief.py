"""Tests del briefing compuesto (Fase 46: una llamada, todo el contexto)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.test import Client
from django.utils import timezone as dj_timezone

from apps.core.services.brief import company_brief
from apps.filings.models import Company, InsiderTransaction
from apps.fundamentals.models import Statement
from apps.market.models import DailyPrice, DividendPayment
from apps.supply_chain.models import TribunalVerdict


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(
        ticker="KO", name="Coca-Cola", cik="0000021344", sic="2080", exchange="NYSE"
    )


def _seed_fundamentals(company: Company) -> None:
    million = 1_000_000
    for year, revenue in ((2024, 100 * million), (2025, 120 * million)):
        for stype, data in (
            (
                "income",
                {
                    "total_revenue": revenue,
                    "total_gross_profit": 60 * million,
                    "diluted_eps": 2.5,
                    "weighted_ave_diluted_shares_os": 10 * million,
                },
            ),
            (
                "balance",
                {
                    "total_liabilities": 40 * million,
                    "total_equity": 80 * million,
                    "cash_and_equivalents": 10 * million,
                },
            ),
            (
                "cash",
                {
                    "net_cash_from_operating_activities": 30 * million,
                    "purchase_of_plant_property_and_equipment": 5 * million,
                },
            ),
        ):
            Statement.objects.create(
                company=company,
                statement_type=stype,
                period_end=f"{year}-12-31",
                fiscal_period="FY",
                data=data,
            )
    DailyPrice.objects.create(company=company, trade_date=date(2026, 8, 20), close=60.0)


def _seed_verdict(company: Company, *, rationale: str = "sentencia") -> None:
    TribunalVerdict.objects.create(
        company=company,
        source="hunt",
        verdict="BUY",
        rationale=rationale,
        model="deepseek/deepseek-v4-flash",
    )


@pytest.mark.django_db
def test_full_brief_contains_every_section(company: Company) -> None:
    _seed_fundamentals(company)
    _seed_verdict(company)
    InsiderTransaction.objects.create(
        company=company,
        accession_number="a1",
        row_index=0,
        transaction_date=dj_timezone.now().date(),
        filing_date=dj_timezone.now().date(),
        reporter_name="CFO",
        reporter_role="CFO",
        is_officer=True,
        shares=1000,
        price_per_share=50.0,
        total_value=50_000.0,
    )
    DividendPayment.objects.create(
        company=company, ex_date=date.today() - timedelta(days=30), amount=0.48
    )

    brief = company_brief("ko")  # normaliza mayúsculas

    assert brief["ticker"] == "KO"
    assert brief["name"] == "Coca-Cola"
    # Secciones pobladas
    assert brief["ratios"]["gross_margin"] is not None or "error" not in brief["ratios"]
    assert set(brief["scoring"]) == {"piotroski_f_score", "altman_z_score", "altman_zone"}
    assert brief["valuation"]["pe_ratio"] == pytest.approx(60.0 / 2.5)
    assert brief["fair_value"]["ticker"] == "KO"
    assert brief["verdict"]["verdict"] == "BUY"
    assert len(brief["verdict"]["rationale"]) <= 300
    assert brief["insiders"]["purchases_count"] == 1
    assert brief["dividends"]["has_dividend"] is True
    assert isinstance(brief["news"], list)
    # Contexto cuantitativo listo para prompt: 3 líneas no vacías
    assert len(brief["quant_context"]) == 3
    assert all(isinstance(line, str) and line for line in brief["quant_context"])


@pytest.mark.django_db
def test_brief_trims_long_rationale(company: Company) -> None:
    long_rationale = "x" * 500 + " cola importante"
    _seed_verdict(company, rationale=long_rationale)
    brief = company_brief("KO")
    trimmed = brief["verdict"]["rationale"]
    assert len(trimmed) <= 300
    assert trimmed.endswith("…")
    assert "cola importante" not in trimmed  # lo cortado se pierde aquí a propósito


@pytest.mark.django_db
def test_brief_degrades_gracefully(company: Company) -> None:
    """Empresa sin nada: secciones con nota/error, briefing completo igualmente."""
    _company_stub = company  # sin statements ni precios ni veredictos
    brief = company_brief("KO")

    assert "error" in brief["ratios"]  # sin statements anuales completos
    assert "note" in brief["scoring"]
    assert "note" in brief["valuation"]
    assert "note" in brief["verdict"]
    assert brief["outcome_stats"] is None
    assert "error" in brief["proposal"]  # propuesta exige veredicto previo
    assert brief["insiders"]["purchases_count"] == 0
    assert brief["dividends"]["has_dividend"] is False
    assert brief["news"] == []  # SearXNG caído/inaccesible → lista vacía silenciosa


@pytest.mark.django_db
def test_brief_unknown_ticker_raises() -> None:
    with pytest.raises(ValueError, match="no ingerida"):
        company_brief("GHOST")


@pytest.mark.django_db
def test_brief_endpoint() -> None:
    client = Client()
    missing = client.get("/api/v1/companies/GHOST/brief")
    assert missing.status_code == 404

    Company.objects.create(ticker="KOB", cik="0000021344", exchange="NYSE")
    response = client.get("/api/v1/companies/KOB/brief?days=30")
    assert response.status_code == 200
    body = response.json()
    assert body["ticker"] == "KOB"
    assert "quant_context" in body


@pytest.mark.django_db
def test_brief_bank_neutralizes_leverage_ratios(db) -> None:
    """F46: banco → D/E y current_ratio a None en el briefing."""
    from datetime import date

    bank = Company.objects.create(ticker="BANK", cik="0000000042", sic="6022")
    for stype, data in (
        ("income", {"total_revenue": 100.0}),
        ("balance", {"total_liabilities": 900.0, "total_equity": 100.0}),
        ("cash", {"net_cash_from_operating_activities": 10.0}),
    ):
        Statement.objects.create(
            company=bank,
            statement_type=stype,
            period_end=date(2025, 12, 31),
            fiscal_period="FY",
            data=data,
        )
    brief = company_brief("BANK")
    assert "error" not in brief["ratios"]
    assert brief["ratios"]["debt_to_equity"] is None
    assert brief["ratios"]["current_ratio"] is None
