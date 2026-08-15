"""Métricas puras del dominio bancario/seguros sobre XBRL ya persistido.

Los ratios industriales (Altman, Piotroski, Deuda/Equity) no aplican a banca.
Este módulo calcula las métricas propias del sector a partir de los datos
XBRL de la SEC almacenados en fundamentals_statement, sin proxies ni
placeholders: si un campo falta, la métrica es None.
"""

from __future__ import annotations

from typing import Any

from apps.fundamentals.services.ratios import _div


def roe(net_income: float | None, total_common_equity: float | None) -> float | None:
    """Return on Equity = net income / common equity."""
    return _div(net_income, total_common_equity)


def net_interest_margin(
    net_interest_income: float | None, interest_income: float | None
) -> float | None:
    """NIM = net interest income / total interest income (proxy XBRL)."""
    return _div(net_interest_income, interest_income)


def loan_to_deposit(
    loans_and_leases: float | None, customer_deposits: float | None
) -> float | None:
    """LDR = loans and leases / customer deposits."""
    return _div(loans_and_leases, customer_deposits)


def provision_ratio(
    provision_for_credit_losses: float | None, loans_and_leases: float | None
) -> float | None:
    """Ratio de provisiones = provision for credit losses / loans and leases."""
    return _div(provision_for_credit_losses, loans_and_leases)


def bank_metrics_snapshot(company: Any) -> dict[str, float | None]:
    """Calcula las 4 métricas bancarias del statement más reciente por tipo."""
    from apps.fundamentals.models import Statement

    income = (
        Statement.objects.filter(company=company, statement_type="income")
        .order_by("-period_end")
        .first()
    )
    balance = (
        Statement.objects.filter(company=company, statement_type="balance")
        .order_by("-period_end")
        .first()
    )
    income_data = income.data if income is not None else {}
    balance_data = balance.data if balance is not None else {}
    net_income = income_data.get("net_income")
    equity = balance_data.get("total_common_equity") or balance_data.get("common_equity")
    nii = income_data.get("net_interest_income")
    interest_income = income_data.get("total_interest_income")
    loans = balance_data.get("loans_and_leases") or balance_data.get("net_loans_and_leases")
    deposits = balance_data.get("customer_deposits") or balance_data.get(
        "interest_bearing_deposits"
    )
    provisions = income_data.get("provision_for_credit_losses") or income_data.get(
        "provision_for_loan_losses"
    )
    return {
        "roe": roe(net_income, equity),
        "net_interest_margin": net_interest_margin(nii, interest_income),
        "loan_to_deposit_ratio": loan_to_deposit(loans, deposits),
        "provision_ratio": provision_ratio(provisions, loans),
    }
