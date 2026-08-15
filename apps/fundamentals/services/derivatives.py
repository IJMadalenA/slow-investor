"""Motor de derivadas financieras calculadas localmente (sin LLM).

El Tribunal inyecta estas métricas precalculadas en el prompt del Quant para
que el LLM nunca tenga que derivar signos contables por su cuenta: CAGR de
ingresos 3Y/5Y y conversión FCF/Net Income salen de la DB (XBRL), redondeadas
y None-safe.

ponytail: fuente única = Statement XBRL fiscal anual (fiscal_period="FY").
Si se necesita CAGR sectorial o medias móviles, ampliar aquí, no en el prompt.
"""

from __future__ import annotations

from typing import Any

from apps.fundamentals.services.ratios import _div


def cagr(start: float | None, end: float | None, years: int) -> float | None:
    """Tasa de crecimiento anual compuesta. None si faltan datos o signo inválido."""
    if start is None or end is None:
        return None
    if start <= 0 or years <= 0:
        return None
    return round((end / start) ** (1.0 / years) - 1.0, 6)


def fcf_to_net_income(fcf: float | None, net_income: float | None) -> float | None:
    """Calidad de ganancias: qué proporción del ingreso neto se convierte en FCF."""
    if net_income is None or net_income == 0:
        return None
    return _div(fcf, net_income)


def _fy_revenues(company: Any, limit: int) -> list[float]:
    from apps.fundamentals.models import Statement

    rows = Statement.objects.filter(
        company=company, statement_type="income", fiscal_period="FY"
    ).order_by("-period_end")[:limit]
    revenues: list[float] = []
    for row in rows:
        value = (row.data or {}).get("total_revenue")
        if isinstance(value, (int, float)):
            revenues.append(float(value))
    return revenues


def revenue_cagr(company: Any, years: int) -> float | None:
    """CAGR de ingresos entre el FY más reciente y el FY de hace `years` años."""
    revenues = _fy_revenues(company, years + 1)
    if len(revenues) < years + 1:
        return None
    return cagr(revenues[0], revenues[-1], years)


def derivatives_snapshot(company: Any) -> dict[str, float | None]:
    """Métricas derivadas para el payload del Quant: cagr_3y, cagr_5y, fcf_to_ni."""
    from apps.fundamentals.models import Statement

    income = (
        Statement.objects.filter(company=company, statement_type="income", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    cash_flow = (
        Statement.objects.filter(company=company, statement_type="cash", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    net_income = (income.data or {}).get("net_income") if income else None
    fcf: float | None = None
    if cash_flow:
        ocf = (cash_flow.data or {}).get("net_cash_from_operating_activities")
        capex = (cash_flow.data or {}).get("purchase_of_plant_property_and_equipment")
        if isinstance(ocf, (int, float)) and isinstance(capex, (int, float)):
            fcf = float(ocf) - float(capex)
    return {
        "revenue_cagr_3y": revenue_cagr(company, 3),
        "revenue_cagr_5y": revenue_cagr(company, 5),
        "fcf_to_net_income": fcf_to_net_income(
            fcf, float(net_income) if isinstance(net_income, (int, float)) else None
        ),
    }
