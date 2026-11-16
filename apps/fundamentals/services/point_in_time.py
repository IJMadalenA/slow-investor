"""Factores reconstruidos con la información disponible en la fecha de señal."""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

from apps.fundamentals.models import Statement, ValuationFact
from apps.fundamentals.services.ratios import _div
from apps.fundamentals.services.scoring import (
    calculate_altman_z_score,
    calculate_piotroski_f_score,
)
from apps.fundamentals.services.statements import common_periods
from apps.market.models import DailyPrice
from apps.market.services.valuation import market_cap
from apps.supply_chain.models import Extraction


def statements_as_of(company: Any, as_of: date):
    """Statements presentados antes o en `as_of` (nunca futuros)."""
    return Statement.objects.filter(
        company=company, filed_date__isnull=False, filed_date__lte=as_of
    )


def _close_as_of(company: Any, as_of: date) -> float | None:
    row = (
        DailyPrice.objects.filter(company=company, trade_date__lte=as_of)
        .exclude(close=0)
        .order_by("-trade_date")
        .values("adj_close", "close")
        .first()
    )
    if row is None:
        return None
    price = row["close"] if row["close"] is not None else row["adj_close"]
    return float(price) if price else None


def _merged(statements: Any, period: date) -> dict[str, Any] | None:
    rows = list(statements.filter(period_end=period).values_list("statement_type", "data"))
    if len(rows) < 3:
        return None
    merged: dict[str, Any] = {}
    for _type, data in rows:
        merged.update(data or {})
    return merged


def scoring_snapshot_as_of(company: Any, as_of: date) -> dict[str, Any] | None:
    """Últimos dos anuales disponibles en `as_of`, con market cap de ese día."""
    statements = statements_as_of(company, as_of)
    common = common_periods(statements.filter(fiscal_period="FY"))
    if not common:
        return None
    current = _merged(statements, common[-1])
    if current is None:
        return None
    previous = _merged(statements, common[-2]) if len(common) > 1 else {}
    if previous is None:
        previous = {}
    price = _close_as_of(company, as_of)
    shares = current.get("weighted_ave_diluted_shares_os") or current.get(
        "weighted_ave_basic_shares_os"
    )
    mcap = market_cap(price, float(shares)) if shares is not None else None
    return {
        "current": current,
        "previous": previous,
        "market_cap": mcap,
        "period_end": common[-1],
    }


def _momentum_6m(company: Any, as_of: date) -> float | None:
    rows = list(
        DailyPrice.objects.filter(company=company, trade_date__lte=as_of)
        .exclude(close=0)
        .order_by("-trade_date")
        .values("adj_close", "close")[:127]
    )
    if len(rows) < 127:
        return None

    def price(row: dict[str, Any]) -> float:
        return float(row["adj_close"] if row["adj_close"] is not None else row["close"])

    base, final = price(rows[-1]), price(rows[0])
    return final / base - 1 if base > 0 else None


def _supply_verdict(company: Any, as_of: date) -> str | None:
    value = (
        Extraction.objects.filter(company=company, created_at__date__lte=as_of, status="ok")
        .exclude(strategic_verdict="")
        .order_by("-created_at")
        .values_list("strategic_verdict", flat=True)
        .first()
    )
    return value or None


def factor_snapshot_as_of(company: Any, as_of: date) -> dict[str, Any]:
    """Factores de la empresa usando solo datos publicados antes de `as_of`."""
    snapshot = scoring_snapshot_as_of(company, as_of)
    if snapshot is None:
        return {}
    current = snapshot["current"]
    previous = snapshot["previous"]
    price = _close_as_of(company, as_of)
    fact = (
        ValuationFact.objects.filter(company=company, period_end__lte=as_of - timedelta(days=90))
        .exclude(fair_value=None)
        .order_by("-period_end")
        .values("fair_value")
        .first()
    )
    revenue = current.get("total_revenue")
    ocf = current.get("net_cash_from_operating_activities")
    capex = current.get("purchase_of_plant_property_and_equipment")
    fcf = float(ocf) - abs(float(capex)) if ocf is not None and capex is not None else None
    mcap = snapshot["market_cap"]
    return {
        "piotroski": calculate_piotroski_f_score(current, previous),
        "altman": calculate_altman_z_score(current, mcap),
        "valuation_margin": (
            float(fact["fair_value"]) / price - 1 if fact and price and price > 0 else None
        ),
        "roe": _div(current.get("net_income"), current.get("total_equity")),
        "gross_margin": _div(current.get("total_gross_profit"), revenue),
        "fcf_margin": _div(fcf, revenue),
        "momentum_6m": _momentum_6m(company, as_of),
        "market_cap": mcap,
        "size_log": math.log10(mcap) if mcap and mcap > 0 else None,
        "price": price,
        "supply_verdict": _supply_verdict(company, as_of),
        "filed_latest": snapshot["period_end"],
    }
