"""Tests de ratios: funciones puras con números exactos + edge cases."""

import pytest

from apps.fundamentals.services.ratios import (
    compute_ratios,
    current_ratio,
    free_cash_flow,
)

INCOME = {
    "total_revenue": 1000.0,
    "total_gross_profit": 400.0,
    "total_operating_income": 150.0,
    "net_income": 100.0,
}

BALANCE = {
    "total_current_assets": 500.0,
    "total_current_liabilities": 250.0,
    "cash_and_equivalents": 100.0,
    "short_term_investments": 50.0,
    "accounts_receivable": 150.0,
    "total_assets": 2000.0,
    "total_liabilities": 800.0,
    "total_equity": 1200.0,
}

CASH = {
    "net_cash_from_operating_activities": 300.0,
    "purchase_of_plant_property_and_equipment": 100.0,
}


def test_compute_ratios_exact() -> None:
    assert compute_ratios(INCOME, BALANCE, CASH) == {
        "current_ratio": 2.0,
        "quick_ratio": 1.2,
        "debt_to_equity": round(800 / 1200, 6),
        "gross_margin": 0.4,
        "operating_margin": 0.15,
        "net_margin": 0.1,
        "return_on_equity": round(100 / 1200, 6),
        "return_on_assets": 0.05,
        "free_cash_flow": 200.0,
        "fcf_margin": 0.2,
    }


def test_missing_data_is_none() -> None:
    assert current_ratio({}) is None
    assert current_ratio({"total_current_assets": 10.0}) is None


def test_div_by_zero_is_none() -> None:
    assert current_ratio({"total_current_assets": 10.0, "total_current_liabilities": 0.0}) is None


def test_fcf_requires_both_inputs() -> None:
    assert free_cash_flow({"net_cash_from_operating_activities": 10.0}) is None
    assert free_cash_flow({"purchase_of_plant_property_and_equipment": 10.0}) is None


def test_negative_capex_fcf() -> None:
    assert (
        free_cash_flow(
            {
                "net_cash_from_operating_activities": 300.0,
                "purchase_of_plant_property_and_equipment": -100.0,
            }
        )
        == 400.0
    )


@pytest.mark.parametrize("bad", [None, "", "garbage"])
def test_non_numeric_input_is_none(bad) -> None:
    assert current_ratio({"total_current_assets": bad, "total_current_liabilities": 2.0}) is None
