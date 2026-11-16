"""Point-in-time: un statement solo existe para el modelo desde su filing."""

from __future__ import annotations

from datetime import date

import pytest
from django.core.management import call_command

from apps.filings.models import Company, Filing
from apps.fundamentals.models import Statement
from apps.fundamentals.services.point_in_time import (
    factor_snapshot_as_of,
    scoring_snapshot_as_of,
)
from apps.market.models import DailyPrice


@pytest.mark.django_db
def test_backfill_filed_date_from_earliest_filing() -> None:
    company = Company.objects.create(ticker="PIT")
    Filing.objects.create(
        company=company,
        accession_number="0001-26-000001",
        form_type="10-K",
        filing_date=date(2026, 3, 1),
        period_of_report=date(2025, 12, 31),
    )
    Filing.objects.create(
        company=company,
        accession_number="0001-26-000002",
        form_type="10-K",
        filing_date=date(2026, 2, 20),
        period_of_report=date(2025, 12, 31),
    )
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=date(2025, 12, 31),
        fiscal_period="FY",
        data={"total_revenue": 100},
    )
    call_command("backfill_statement_filed_dates")
    statement = Statement.objects.get(company=company)
    assert statement.filed_date == date(2026, 2, 20)


@pytest.mark.django_db
def test_snapshot_as_of_excludes_future_filings() -> None:
    company = Company.objects.create(ticker="PIT2")
    for statement_type, data in (
        ("income", {"total_revenue": 100, "net_income": 10}),
        ("balance", {"total_assets": 100}),
        ("cash", {"net_cash_from_operating_activities": 12}),
    ):
        Statement.objects.create(
            company=company,
            statement_type=statement_type,
            period_end=date(2025, 12, 31),
            fiscal_period="FY",
            filed_date=date(2026, 2, 20),
            data=data,
        )
    assert scoring_snapshot_as_of(company, date(2026, 1, 15)) is None
    assert scoring_snapshot_as_of(company, date(2026, 3, 1)) is not None


@pytest.mark.django_db
def test_factor_snapshot_uses_only_available_data() -> None:
    company = Company.objects.create(ticker="FACT")
    for statement_type, data in (
        (
            "income",
            {
                "total_revenue": 100,
                "net_income": 10,
                "total_gross_profit": 40,
                "weighted_ave_diluted_shares_os": 10,
            },
        ),
        (
            "balance",
            {
                "total_assets": 200,
                "total_current_assets": 80,
                "total_current_liabilities": 40,
                "long_term_debt": 20,
                "retained_earnings": 30,
                "total_liabilities": 100,
                "total_equity": 100,
            },
        ),
        (
            "cash",
            {
                "net_cash_from_operating_activities": 20,
                "purchase_of_plant_property_and_equipment": 5,
            },
        ),
    ):
        Statement.objects.create(
            company=company,
            statement_type=statement_type,
            period_end=date(2025, 12, 31),
            fiscal_period="FY",
            filed_date=date(2026, 2, 20),
            data=data,
        )
    DailyPrice.objects.create(company=company, trade_date=date(2026, 3, 2), close=10)
    snapshot = factor_snapshot_as_of(company, date(2026, 3, 5))
    assert snapshot["gross_margin"] == pytest.approx(0.4)
    assert snapshot["fcf_margin"] == pytest.approx(0.15)
    assert snapshot["market_cap"] == pytest.approx(100)
