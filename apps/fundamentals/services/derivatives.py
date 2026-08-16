"""Motor de derivadas financieras calculadas localmente (sin LLM).

El Tribunal inyecta estas métricas precalculadas en el prompt del Quant para
que el LLM nunca tenga que derivar signos contables por su cuenta: CAGR de
ingresos 3Y/5Y y conversión FCF/Net Income salen de la DB (XBRL), redondeadas
y None-safe.

ponytail: fuente única = Statement XBRL fiscal anual (fiscal_period="FY").
Si se necesita CAGR sectorial o medias móviles, ampliar aquí, no en el prompt.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from apps.fundamentals.services.ratios import _div


def cagr(start: float | None, end: float | None, years: int) -> float | None:
    """Tasa de crecimiento anual compuesta. None si faltan datos o signo inválido."""
    if start is None or end is None:
        return None
    if start <= 0 or end <= 0 or years <= 0:
        return None
    return round((end / start) ** (1.0 / years) - 1.0, 6)


def fcf_to_net_income(fcf: float | None, net_income: float | None) -> float | None:
    """Calidad de ganancias: qué proporción del ingreso neto se convierte en FCF."""
    if net_income is None or net_income == 0:
        return None
    return _div(fcf, net_income)


def _fy_revenues(company: Any, limit: int) -> list[tuple[date, float]]:
    from apps.fundamentals.models import Statement

    rows = Statement.objects.filter(
        company=company, statement_type="income", fiscal_period="FY"
    ).order_by("-period_end")[:limit]
    revenues: list[tuple[date, float]] = []
    for row in rows:
        value = (row.data or {}).get("total_revenue")
        if isinstance(value, (int, float)):
            revenues.append((row.period_end, float(value)))
    return revenues


def revenue_cagr(company: Any, years: int) -> float | None:
    """CAGR de ingresos entre el FY más reciente y el FY de hace `years` años.

    El lapso temporal debe corresponder a `years` años fiscales (margen ±30
    días por ajustes contables). Un span menor o mayor invalida el cálculo:
    evita etiquetar como "3Y" un crecimiento medido sobre 2 o 5 años.
    """
    revenues = _fy_revenues(company, years + 1)
    if len(revenues) < years + 1:
        return None
    span_days = (revenues[0][0] - revenues[-1][0]).days
    if abs(span_days - years * 365) > 30:
        return None
    start_value = revenues[-1][1]  # FY base histórico (más antiguo)
    end_value = revenues[0][1]  # FY actual (más reciente)
    return cagr(start_value, end_value, years)


def derivatives_snapshot(company: Any) -> dict[str, float | None]:
    """Métricas derivadas para el payload del Quant: cagr_3y, cagr_5y, fcf_to_ni.

    FCF y Net Income deben coincidir en el mismo period_end: si el último
    cash flow anual no corresponde al último income anual, fcf_to_ni es None.
    """
    from apps.fundamentals.models import Statement

    income = (
        Statement.objects.filter(company=company, statement_type="income", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    net_income: float | None = None
    fcf: float | None = None
    if income:
        value = (income.data or {}).get("net_income")
        if isinstance(value, (int, float)):
            net_income = float(value)
        cash_flow = Statement.objects.filter(
            company=company,
            statement_type="cash",
            fiscal_period="FY",
            period_end=income.period_end,
        ).first()
        if cash_flow:
            ocf = (cash_flow.data or {}).get("net_cash_from_operating_activities")
            capex = (cash_flow.data or {}).get("purchase_of_plant_property_and_equipment")
            if isinstance(ocf, (int, float)) and isinstance(capex, (int, float)):
                fcf = float(ocf) - float(capex)
    return {
        "revenue_cagr_3y": revenue_cagr(company, 3),
        "revenue_cagr_5y": revenue_cagr(company, 5),
        "fcf_to_net_income": fcf_to_net_income(fcf, net_income),
    }
