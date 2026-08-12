"""Ratios Deep Value como funciones puras sobre dicts XBRL.

Input: dicts planos (Statement.data). Ningún ratio lanza:
división inválida o dato ausente → None.
"""

from __future__ import annotations

from typing import Any


def _div(num: Any, den: Any) -> float | None:
    if num is None or den is None:
        return None
    try:
        return round(float(num) / float(den), 6)
    except (ZeroDivisionError, ValueError):
        return None


def current_ratio(balance: dict[str, Any]) -> float | None:
    return _div(balance.get("total_current_assets"), balance.get("total_current_liabilities"))


def quick_ratio(balance: dict[str, Any]) -> float | None:
    liquid = sum(
        float(v)
        for v in (
            balance.get("cash_and_equivalents"),
            balance.get("short_term_investments"),
            balance.get("accounts_receivable"),
        )
        if v is not None
    )
    return _div(liquid, balance.get("total_current_liabilities"))


def debt_to_equity(balance: dict[str, Any]) -> float | None:
    return _div(balance.get("total_liabilities"), balance.get("total_equity"))


def gross_margin(income: dict[str, Any]) -> float | None:
    return _div(income.get("total_gross_profit"), income.get("total_revenue"))


def operating_margin(income: dict[str, Any]) -> float | None:
    return _div(income.get("total_operating_income"), income.get("total_revenue"))


def net_margin(income: dict[str, Any]) -> float | None:
    return _div(income.get("net_income"), income.get("total_revenue"))


def return_on_equity(income: dict[str, Any], balance: dict[str, Any]) -> float | None:
    return _div(income.get("net_income"), balance.get("total_equity"))


def return_on_assets(income: dict[str, Any], balance: dict[str, Any]) -> float | None:
    return _div(income.get("net_income"), balance.get("total_assets"))


def free_cash_flow(cash: dict[str, Any]) -> float | None:
    ocf = cash.get("net_cash_from_operating_activities")
    capex = cash.get("purchase_of_plant_property_and_equipment")
    if ocf is None or capex is None:
        return None
    return round(float(ocf) - float(capex), 6)


def compute_ratios(
    income: dict[str, Any],
    balance: dict[str, Any],
    cash: dict[str, Any],
) -> dict[str, float | None]:
    fcf = free_cash_flow(cash)
    return {
        "current_ratio": current_ratio(balance),
        "quick_ratio": quick_ratio(balance),
        "debt_to_equity": debt_to_equity(balance),
        "gross_margin": gross_margin(income),
        "operating_margin": operating_margin(income),
        "net_margin": net_margin(income),
        "return_on_equity": return_on_equity(income, balance),
        "return_on_assets": return_on_assets(income, balance),
        "free_cash_flow": fcf,
        "fcf_margin": _div(fcf, income.get("total_revenue")),
    }
