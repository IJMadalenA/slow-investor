"""Tests de API de fundamentales (integración)."""

from datetime import date

import pytest

from apps.filings.models import Company
from apps.fundamentals.models import Statement
from tests.test_ratios import BALANCE, CASH, INCOME


def _make_statement(company: Company, stype: str, period_end: date, data: dict) -> Statement:
    return Statement.objects.create(
        company=company,
        statement_type=stype,
        period_end=period_end,
        fiscal_period="FY",
        data=data,
    )


@pytest.mark.django_db
def test_financials_list_and_filter(client) -> None:
    company = Company.objects.create(ticker="AAPL")
    _make_statement(company, "income", date(2024, 9, 28), {"total_revenue": 1000.0})
    _make_statement(company, "balance", date(2024, 9, 28), {"total_assets": 2000.0})

    resp = client.get("/api/v1/companies/AAPL/financials")
    assert resp.status_code == 200
    assert len(resp.json()) == 2

    resp = client.get("/api/v1/companies/AAPL/financials", {"statement": "income"})
    assert len(resp.json()) == 1
    assert resp.json()[0]["data"]["total_revenue"] == 1000.0

    resp = client.get("/api/v1/companies/AAPL/financials", {"period": "2024-09-28"})
    assert len(resp.json()) == 2


@pytest.mark.django_db
def test_financials_404(client) -> None:
    assert client.get("/api/v1/companies/NOPE/financials").status_code == 404


@pytest.mark.django_db
def test_ratios_endpoint_exact_numbers(client) -> None:
    company = Company.objects.create(ticker="AAPL")
    _make_statement(company, "income", date(2024, 9, 28), INCOME)
    _make_statement(company, "balance", date(2024, 9, 28), BALANCE)
    _make_statement(company, "cash", date(2024, 9, 28), CASH)

    resp = client.get("/api/v1/companies/AAPL/ratios")
    assert resp.status_code == 200
    body = resp.json()
    assert body["period_end"] == "2024-09-28"
    assert body["ratios"]["current_ratio"] == 2.0
    assert body["ratios"]["debt_to_equity"] == round(800 / 1200, 6)
    assert body["ratios"]["free_cash_flow"] == 200.0
    assert body["ratios"]["fcf_margin"] == 0.2


@pytest.mark.django_db
def test_ratios_requires_all_three_statements(client) -> None:
    company = Company.objects.create(ticker="AAPL")
    _make_statement(company, "income", date(2024, 9, 28), INCOME)
    _make_statement(company, "balance", date(2024, 9, 28), BALANCE)

    resp = client.get("/api/v1/companies/AAPL/ratios")
    assert resp.status_code == 404


@pytest.mark.django_db
def test_financials_ingest_invalid_type(client) -> None:
    Company.objects.create(ticker="AAPL")
    resp = client.post("/api/v1/companies/AAPL/financials/ingest?statement=bogus")
    assert resp.status_code == 422


@pytest.mark.django_db
def test_financials_ingest_upstream_error_502(client, monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.core.services.client import UpstreamError
    from apps.fundamentals import api as fundamentals_api

    def boom(ticker: str, statement_type: str, *, period: str = "annual") -> None:
        raise UpstreamError("SEC 429")

    monkeypatch.setattr(fundamentals_api, "ingest_statements", boom)
    resp = client.post("/api/v1/companies/aapl/financials/ingest")
    assert resp.status_code == 502
    assert "SEC upstream" in resp.json()["detail"]
