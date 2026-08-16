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


def test_cagr_negative_end_does_not_crash() -> None:
    # Regresión F25.5: base negativa con exponente fraccionario -> complejo -> TypeError.
    assert cagr(100.0, -50.0, 3) is None
    assert cagr(121.0, 0.0, 5) is None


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
            period_end=f"{2022 + i}-09-28",
            fiscal_period="FY",
            data={"total_revenue": revenue},
        )
    assert revenue_cagr(company, 3) == pytest.approx(0.1)


@pytest.mark.django_db
def test_revenue_cagr_positive_growth_pltr_style() -> None:
    # Regresión F25.6: crecimiento real (PLTR 2019-2024) jamás debe dar negativo.
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="PLTR")
    revenues = [0.74, 1.09, 1.54, 1.91, 2.23, 2.87]
    for i, revenue in enumerate(revenues):
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=f"{2019 + i}-12-31",
            fiscal_period="FY",
            data={"total_revenue": revenue},
        )
    assert revenue_cagr(company, 5) == pytest.approx(0.3115, rel=0.01)
    cagr_3y = revenue_cagr(company, 3)
    assert cagr_3y is not None
    assert cagr_3y > 0


@pytest.mark.django_db
def test_revenue_cagr_rejects_gap_in_history() -> None:
    # F25.5: 4 filas FY pero con un hueco (2023 falta) -> span real 5 años, NO 3.
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="GAPY")
    for period_end, revenue in [
        ("2025-09-28", 133.1),
        ("2024-09-28", 121.0),
        ("2022-09-28", 110.0),
        ("2020-09-28", 100.0),
    ]:
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=period_end,
            fiscal_period="FY",
            data={"total_revenue": revenue},
        )
    assert revenue_cagr(company, 3) is None


@pytest.mark.django_db
def test_revenue_cagr_rejects_short_span() -> None:
    # F25.5: 4 filas FY en menos de 3 años -> no es un CAGR de 3 años.
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="SHORT")
    for period_end, revenue in [
        ("2025-09-28", 133.1),
        ("2025-06-30", 121.0),
        ("2025-03-31", 110.0),
        ("2024-12-31", 100.0),
    ]:
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=period_end,
            fiscal_period="FY",
            data={"total_revenue": revenue},
        )
    assert revenue_cagr(company, 3) is None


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
            period_end=f"{2022 + i}-06-30",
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
def test_derivatives_snapshot_rejects_misaligned_cash() -> None:
    # F25.5: cash flow de otro FY -> fcf_to_net_income debe ser None.
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="MIS")
    for i in range(4):
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=f"{2022 + i}-06-30",
            fiscal_period="FY",
            data={"total_revenue": 100.0 + i, "net_income": 50.0},
        )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end="2024-06-30",
        fiscal_period="FY",
        data={
            "net_cash_from_operating_activities": 90.0,
            "purchase_of_plant_property_and_equipment": 10.0,
        },
    )
    snapshot = derivatives_snapshot(company)
    assert snapshot["fcf_to_net_income"] is None


@pytest.mark.django_db
def test_derivatives_snapshot_none_safe() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="EMPTY")
    snapshot = derivatives_snapshot(company)
    assert snapshot == {"revenue_cagr_3y": None, "revenue_cagr_5y": None, "fcf_to_net_income": None}
