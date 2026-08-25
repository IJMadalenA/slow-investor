"""Tendencias multi-año de calidad (Fase 52.1): Piotroski y Altman por periodo.

Reconstruye la serie anual completa de scores deterministas sobre statements
FY ya ingestados. El market cap histórico se reconstruye sin red: shares
diluted del income del periodo x close de DailyPrice más cercana al period_end
(ventana ±30 días). Sin precio cercano → Z None, fila intacta: jamás inventado.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from apps.fundamentals.models import Statement
from apps.fundamentals.services.scoring import (
    altman_zone,
    calculate_altman_z_score,
    calculate_piotroski_f_score,
    missing_critical_fields,
)
from apps.fundamentals.services.statements import common_periods
from apps.market.models import DailyPrice
from apps.market.services.valuation import market_cap

DEFAULT_YEARS = 5
PRICE_WINDOW_DAYS = 30


def _historical_market_cap(company_id: Any, period_end: Any, shares: Any) -> float | None:
    """Close más cercana al period_end dentro de ±30d x shares del periodo."""
    if shares is None or float(shares) <= 0:
        return None
    window = DailyPrice.objects.filter(
        company_id=company_id,
        trade_date__gte=period_end - timedelta(days=PRICE_WINDOW_DAYS),
        trade_date__lte=period_end + timedelta(days=PRICE_WINDOW_DAYS),
        close__isnull=False,
    )
    before = window.filter(trade_date__lte=period_end).order_by("-trade_date").first()
    after = window.filter(trade_date__gt=period_end).order_by("trade_date").first()
    candidates = [row for row in (before, after) if row is not None]
    if not candidates:
        return None
    closest = min(candidates, key=lambda row: abs((row.trade_date - period_end).days))
    return market_cap(float(closest.close), float(shares))


def quality_trends(ticker: str, years: int = DEFAULT_YEARS) -> list[dict[str, Any]]:
    """Serie ascendente de calidad por FY común. Ticker desconocido lanza."""
    from apps.filings.models import Company

    symbol = ticker.strip().upper()
    company = Company.objects.filter(ticker=symbol).first()
    if company is None:
        raise ValueError(f"empresa no ingerida: {symbol}")

    statements = Statement.objects.filter(company=company, fiscal_period="FY")
    periods = common_periods(statements)[-years:] if years > 0 else common_periods(statements)

    def merged(period: Any) -> dict[str, Any]:
        income = statements.get(period_end=period, statement_type="income").data
        balance = statements.get(period_end=period, statement_type="balance").data
        cash = statements.get(period_end=period, statement_type="cash").data
        return {**balance, **income, **cash}

    # Merge único por periodo: sin él, cada iteración re-consultaría el periodo
    # previo que la vuelta anterior ya trajo.
    merged_by_period = {period: merged(period) for period in periods}

    trends: list[dict[str, Any]] = []
    for index, period in enumerate(periods):
        current = merged_by_period[period]
        previous = merged_by_period[periods[index - 1]] if index > 0 else {}
        revenue = current.get("total_revenue")
        net_income = current.get("net_income")
        f_score = calculate_piotroski_f_score(current, previous) if previous else None
        shares = current.get("weighted_ave_diluted_shares_os") or current.get(
            "weighted_ave_basic_shares_os"
        )
        z = calculate_altman_z_score(current, _historical_market_cap(company.id, period, shares))
        trends.append(
            {
                "period_end": str(period),
                "revenue": float(revenue) if revenue is not None else None,
                "net_income": float(net_income) if net_income is not None else None,
                "piotroski_f_score": f_score,
                "altman_z_score": round(z, 3) if z is not None else None,
                "altman_zone": altman_zone(z),
                # Por qué los scores son None (si lo son): campos críticos que
                # el parser no extrajo ese año. Hallazgo del dogfood F52.
                "data_gaps": missing_critical_fields(current),
            }
        )
    return trends
