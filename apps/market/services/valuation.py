"""Métricas de valuación — funciones puras sobre dicts JSONB de statements + precio."""

from __future__ import annotations

from typing import Any

from apps.fundamentals.models import Statement
from apps.fundamentals.services.ratios import _div
from apps.market.models import DailyPrice


def market_cap(price: float | None, shares: float | None) -> float | None:
    if price is None or shares is None or shares <= 0:
        return None
    return float(price * shares)


def pe_ratio(price: float | None, eps: float | None) -> float | None:
    if price is None or eps is None or eps <= 0:
        return None
    return _div(price, eps)


def pb_ratio(price: float | None, equity_per_share: float | None) -> float | None:
    if price is None or equity_per_share is None or equity_per_share <= 0:
        return None
    return _div(price, equity_per_share)


def ps_ratio(market_cap_value: float | None, revenue: float | None) -> float | None:
    if market_cap_value is None or revenue is None or revenue <= 0:
        return None
    return _div(market_cap_value, revenue)


def enterprise_value(
    market_cap_value: float | None, total_liabilities: float | None, cash: float | None
) -> float | None:
    if market_cap_value is None:
        return None
    return float(market_cap_value + (total_liabilities or 0.0) - (cash or 0.0))


def ebitda(
    operating_income: float | None, depreciation_and_amortization: float | None
) -> float | None:
    if operating_income is None:
        return None
    return float(operating_income + (depreciation_and_amortization or 0.0))


def ev_to_ebitda(enterprise_value_value: float | None, ebitda_value: float | None) -> float | None:
    if enterprise_value_value is None or ebitda_value is None or ebitda_value <= 0:
        return None
    return _div(enterprise_value_value, ebitda_value)


def dividend_yield(dividends_per_share: float | None, price: float | None) -> float | None:
    if dividends_per_share is None or price is None or dividends_per_share <= 0 or price <= 0:
        return None
    return _div(dividends_per_share, price)


def compute_valuation(
    ticker: str,
    price: float | None,
    income: dict[str, Any] | None,
    balance: dict[str, Any] | None,
    cash_flow: dict[str, Any] | None,
) -> dict[str, Any]:
    shares = None
    eps = None
    revenue = None
    net_income = None
    op_income = None
    dps = None
    if income:
        shares = income.get("weighted_ave_diluted_shares_os") or income.get(
            "weighted_ave_basic_shares_os"
        )
        eps = income.get("diluted_eps") or income.get("basic_eps")
        revenue = income.get("total_revenue")
        net_income = income.get("net_income")
        op_income = income.get("total_operating_income")
        dps = income.get("cash_dividends_per_share")
    equity = None
    liabilities = None
    cash_and_eq = None
    if balance:
        equity = balance.get("total_equity")
        liabilities = balance.get("total_liabilities")
        cash_and_eq = balance.get("cash_and_equivalents")
    d_a = cash_flow.get("depreciation_and_amortization") if cash_flow else None

    mcap = market_cap(price, shares)
    ev = enterprise_value(mcap, liabilities, cash_and_eq)
    ebitda_value = ebitda(op_income, d_a)
    return {
        "ticker": ticker.upper(),
        "price": price,
        "shares_outstanding": shares,
        "eps_ttm": eps,
        "market_cap": mcap,
        "pe_ratio": pe_ratio(price, eps),
        "pb_ratio": pb_ratio(price, _div(equity, shares)),
        "ps_ratio": ps_ratio(mcap, revenue),
        "enterprise_value": ev,
        "ebitda": ebitda_value,
        "ev_to_ebitda": ev_to_ebitda(ev, ebitda_value),
        "dividend_yield": dividend_yield(dps, price),
        "net_income": net_income,
        "total_revenue": revenue,
        "total_equity": equity,
    }


def _latest_statement_data(company_id: Any, statement_type: str) -> dict | None:
    statement = (
        Statement.objects.filter(
            company_id=company_id, statement_type=statement_type, fiscal_period="FY"
        )
        .order_by("-period_end")
        .first()
    )
    return statement.data if statement else None


def valuation_snapshot(company: Any) -> dict | None:
    """Valuación on-the-fly del último anual + último precio. None sin precios."""
    price_row = DailyPrice.objects.filter(company=company).order_by("-trade_date").first()
    if price_row is None or price_row.close is None:
        return None
    return compute_valuation(
        company.ticker,
        price_row.close,
        _latest_statement_data(company.id, "income"),
        _latest_statement_data(company.id, "balance"),
        _latest_statement_data(company.id, "cash"),
    )
