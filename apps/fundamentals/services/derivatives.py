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

from apps.fundamentals.services.ratios import _div, operating_margin

# Umbrales de la capa heurística determinista (F26.2). Un solo bloque tunable.
FLAT_CAGR_MAX = 0.05  # AMBAS ventanas (3Y y 5Y) <= 5% = negocio plano (IBM/CSCO ~4%)
BUNKER_FCF_MIN = 20_000_000_000.0  # FCF absoluto masivo (T ~15B queda fuera)
BUNKER_MARGIN_MIN = 0.10  # margen operativo alto (BRK conglomerado ~13%)
HYPER_5Y_MIN = 0.20  # CAGR 5Y extraordinario
RECENT_CAGR_MAX = 0.02  # CAGR 1Y reciente plano
HYPER_DEBT_EQUITY_MAX = 1.0  # F34.2: deuda > 100% excluye hipercrecimiento
HYPER_3Y_MIN = 0.10  # F34.2: 3Y < 10% = artefacto de fusión, no growth real
PROTECTED_FLAT_SECTORS = {"industrials"}  # sector defensa: plano tolerable si balance sólido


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
    margin: float | None = None
    if income:
        value = (income.data or {}).get("net_income")
        if isinstance(value, (int, float)):
            net_income = float(value)
        margin = operating_margin(income.data or {})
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
                # El capex llega con signo mixto según provider (SEC/FMP):
                # abs() lo normaliza como salida de caja siempre.
                fcf = float(ocf) - abs(float(capex))
    return {
        "revenue_cagr_3y": revenue_cagr(company, 3),
        "revenue_cagr_5y": revenue_cagr(company, 5),
        "fcf_to_net_income": fcf_to_net_income(fcf, net_income),
        "fcf": fcf,
        "operating_margin": margin,
    }


def _debt_to_equity(company: Any) -> float | None:
    """D/E del balance FY más reciente. None si el balance no está ingerido."""
    from apps.fundamentals.models import Statement

    balance = (
        Statement.objects.filter(company=company, statement_type="balance", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    if balance is None:
        return None
    return _div(
        (balance.data or {}).get("total_liabilities"),
        (balance.data or {}).get("total_equity"),
    )


def system_flags(company: Any) -> str:
    """Capa heurística determinista: flags [SYSTEM FLAG] para el reporte del Quant.

    Reglas matemáticas puras sobre datos DB (sin LLM):
    1. Hipercrecimiento volátil: 1Y plano pero 5Y > 20% -> SPECULATIVE_BUY permitido.
       F34.2: el pase exige balance auditable (D/E <= 1.0) y CAGR 3Y >= 10%.
       Sin balance o con 3Y débil no hay bandera: la ausencia de datos
       verificables se asume como riesgo crítico (WBD: 5Y artefacto de fusión,
       3Y 3.3%, deuda 175% -> sin pase de hipercrecimiento).
    2. Negocio plano (AMBAS ventanas 3Y y 5Y <= 5%):
       - Búnker dominante maduro: FCF > $20B y margen operativo > 10% -> exento.
       - Declive (CAGR negativo en alguna ventana) -> value trap, máximo WEAK_SELL, SIEMPRE.
       - Plano en sector protegido (Industrials/Defensa) -> sin cap.
       - Si no: value trap, máximo WEAK_SELL.
    """
    cagr_1y = revenue_cagr(company, 1)
    cagr_5y = revenue_cagr(company, 5)
    cagr_3y = revenue_cagr(company, 3)
    recent_flat = cagr_1y is not None and cagr_1y <= RECENT_CAGR_MAX
    hyper_5y = cagr_5y is not None and cagr_5y > HYPER_5Y_MIN
    debt_to_equity = _debt_to_equity(company)
    debt_sane = debt_to_equity is not None and debt_to_equity <= HYPER_DEBT_EQUITY_MAX
    growth_real = cagr_3y is not None and cagr_3y >= HYPER_3Y_MIN
    if recent_flat and hyper_5y and debt_sane and growth_real:
        return "\n[SYSTEM FLAG: VOLATILE HYPERGROWTH TRAJECTORY. SPECULATIVE_BUY IS PERMITTED.]"
    cagrs = [v for v in (cagr_3y, cagr_5y) if v is not None]
    flat = bool(cagrs) and all(v <= FLAT_CAGR_MAX for v in cagrs)
    if not flat:
        return ""
    snapshot = derivatives_snapshot(company)
    fcf = snapshot["fcf"]
    margin = snapshot["operating_margin"]
    if (
        fcf is not None
        and fcf > BUNKER_FCF_MIN
        and margin is not None
        and margin > BUNKER_MARGIN_MIN
    ):
        return "\n[SYSTEM FLAG: DOMINANT MATURE BUNKER. EXEMPT FROM FLAT-GROWTH PENALTY.]"
    declining = any(v <= 0 for v in cagrs)
    sector_key = (company.sector or "").strip().lower()
    if not declining and any(key in sector_key for key in PROTECTED_FLAT_SECTORS):
        return ""
    return "\n[SYSTEM FLAG: DECLINING VALUE TRAP. ABSOLUTE MAXIMUM RATING ALLOWED: WEAK_SELL.]"


SENTIMENT_TOXIC = -0.25  # umbral de sentimiento mediático tóxico
SENTIMENT_PANIC = -0.5  # pánico extremo: divergencia mediática sin deterioro fundamental


def sentiment_flags(company: Any, sentiment_score: float | None) -> str:
    """c) Matriz heurística: cruce sentimiento mediático x fundamentales.

    Sentimiento Tóxico + FCF Masivo  -> crisis de RR.PP. con fundamentales
    intactos: oportunidad asimétrica (comprar el pánico).
    Sentimiento Tóxico + Declive CAGR -> el mercado confirma el deterioro
    fundamental: trampa de valor validada.
    Pánico extremo (<= -0.5) sin deterioro fundamental -> vigilar entrada
    asimétrica o confirmación de deterioro.
    """
    if sentiment_score is None or sentiment_score > SENTIMENT_TOXIC:
        return ""
    snapshot = derivatives_snapshot(company)
    fcf = snapshot["fcf"]
    if fcf is not None and fcf > BUNKER_FCF_MIN:
        return "\n[SYSTEM FLAG: CRISIS DE RR.PP. FUNDAMENTALES INTACTOS. OPORTUNIDAD ASIMÉTRICA]"
    cagr_3y = revenue_cagr(company, 3)
    cagr_5y = revenue_cagr(company, 5)
    declining = (cagr_3y is not None and cagr_3y <= 0) or (cagr_5y is not None and cagr_5y <= 0)
    if declining:
        return "\n[SYSTEM FLAG: TRAMPA DE VALOR CONFIRMADA POR SENTIMIENTO MEDIÁTICO]"
    if sentiment_score <= SENTIMENT_PANIC:
        return (
            "\n[SYSTEM FLAG: EXTREME MEDIA PANIC WITHOUT FUNDAMENTAL DETERIORATION. "
            "MONITOR FOR ASYMMETRIC ENTRY OR CONFIRMATION.]"
        )
    return ""
