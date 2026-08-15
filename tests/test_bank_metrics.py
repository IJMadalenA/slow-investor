"""Tests del dominio bancario: funciones puras y snapshot XBRL."""

from __future__ import annotations

import pytest

from apps.fundamentals.services.bank_metrics import (
    bank_metrics_snapshot,
    loan_to_deposit,
    net_interest_margin,
    provision_ratio,
    roe,
)


def test_roe_exact() -> None:
    assert roe(100.0, 1000.0) == pytest.approx(0.1)
    assert roe(100.0, 0.0) is None
    assert roe(None, 1000.0) is None


def test_net_interest_margin_exact() -> None:
    assert net_interest_margin(30.0, 120.0) == pytest.approx(0.25)
    assert net_interest_margin(None, 120.0) is None
    assert net_interest_margin(30.0, 0.0) is None


def test_loan_to_deposit_exact() -> None:
    assert loan_to_deposit(800.0, 1000.0) == pytest.approx(0.8)
    assert loan_to_deposit(800.0, 0.0) is None
    assert loan_to_deposit(None, 1000.0) is None


def test_provision_ratio_exact() -> None:
    assert provision_ratio(10.0, 800.0) == pytest.approx(0.0125)
    assert provision_ratio(None, 800.0) is None
    assert provision_ratio(10.0, 0.0) is None


@pytest.mark.django_db
def test_bank_metrics_snapshot_none_safe_without_statements() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="JPM", sic="6021")
    snapshot = bank_metrics_snapshot(company)
    assert snapshot == {
        "roe": None,
        "net_interest_margin": None,
        "loan_to_deposit_ratio": None,
        "provision_ratio": None,
    }


@pytest.mark.django_db
def test_bank_metrics_snapshot_computes_from_xbrl() -> None:
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="JPM", sic="6021")
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end="2025-06-30",
        fiscal_period="FY",
        data={
            "net_income": 58500.0,
            "net_interest_income": 93000.0,
            "total_interest_income": 220000.0,
            "provision_for_credit_losses": 8500.0,
        },
    )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end="2025-06-30",
        fiscal_period="FY",
        data={
            "total_common_equity": 340000.0,
            "loans_and_leases": 1300000.0,
            "customer_deposits": 2400000.0,
        },
    )
    snapshot = bank_metrics_snapshot(company)
    assert snapshot["roe"] == pytest.approx(58500.0 / 340000.0, abs=1e-5)
    assert snapshot["net_interest_margin"] == pytest.approx(93000.0 / 220000.0, abs=1e-5)
    assert snapshot["loan_to_deposit_ratio"] == pytest.approx(1300000.0 / 2400000.0, abs=1e-5)
    assert snapshot["provision_ratio"] == pytest.approx(8500.0 / 1300000.0, abs=1e-5)
