"""Tests del motor de derivadas locales (CAGR, FCF/NI)."""

from __future__ import annotations

import pytest

from apps.fundamentals.services.derivatives import (
    cagr,
    derivatives_snapshot,
    fcf_to_net_income,
    revenue_cagr,
)


def test_cagr_exact() -> None:
    assert cagr(100.0, 121.0, 2) == pytest.approx(0.1)
    assert cagr(100.0, 100.0, 3) == pytest.approx(0.0)


def test_cagr_none_safe() -> None:
    assert cagr(None, 121.0, 2) is None
    assert cagr(100.0, None, 2) is None
    assert cagr(0.0, 121.0, 2) is None
    assert cagr(-5.0, 121.0, 2) is None
    assert cagr(100.0, 121.0, 0) is None


def test_fcf_to_net_income_exact() -> None:
    assert fcf_to_net_income(80.0, 100.0) == pytest.approx(0.8)
    assert fcf_to_net_income(None, 100.0) is None
    assert fcf_to_net_income(80.0, 0.0) is None


@pytest.mark.django_db
def test_revenue_cagr_3y_from_fy_history() -> None:
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="AAPL")
    for i, revenue in enumerate([100.0, 110.0, 121.0, 133.1]):
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=f"2022-09-{28 - i}",
            fiscal_period="FY",
            data={"total_revenue": revenue},
        )
    assert revenue_cagr(company, 3) == pytest.approx(0.1)


@pytest.mark.django_db
def test_revenue_cagr_insufficient_history() -> None:
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="NEW")
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end="2025-09-28",
        fiscal_period="FY",
        data={"total_revenue": 100.0},
    )
    assert revenue_cagr(company, 3) is None


@pytest.mark.django_db
def test_derivatives_snapshot_full() -> None:
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="MSFT")
    for i, revenue in enumerate([100.0, 110.0, 121.0, 133.1]):
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=f"2022-06-{30 - i}",
            fiscal_period="FY",
            data={"total_revenue": revenue, "net_income": 50.0},
        )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end="2025-06-30",
        fiscal_period="FY",
        data={
            "net_cash_from_operating_activities": 90.0,
            "purchase_of_plant_property_and_equipment": 10.0,
        },
    )
    snapshot = derivatives_snapshot(company)
    assert snapshot["revenue_cagr_3y"] == pytest.approx(0.1)
    assert snapshot["fcf_to_net_income"] == pytest.approx(80.0 / 50.0)


@pytest.mark.django_db
def test_derivatives_snapshot_none_safe() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="EMPTY")
    snapshot = derivatives_snapshot(company)
    assert snapshot == {"revenue_cagr_3y": None, "revenue_cagr_5y": None, "fcf_to_net_income": None}
