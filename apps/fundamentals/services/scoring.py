"""Skills deterministas: Piotroski F-Score y Altman Z-Score.

Funciones puras sobre dicts XBRL combinados (income | balance | cash).
Defensivas por diseño: NaN/Inf/None o división inválida → la métrica
afectada se vuelve None; si falta cualquier dato crítico, el score
completo devuelve None en lugar de un número parcial engañoso.

La matemática no alucina: si la SEC no da el dato, no opera.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from apps.fundamentals.models import Statement
from apps.fundamentals.services.ratios import _div
from apps.fundamentals.services.statements import common_periods
from apps.market.models import DailyPrice
from apps.market.services.valuation import market_cap

# Campos críticos para un Piotroski completo (9/9). Cualquiera ausente,
# None o no finito en CUALQUIERA de los dos periodos → None.
_PIOTROSKI_CRITICAL_FIELDS: tuple[str, ...] = (
    "net_income",
    "net_cash_from_operating_activities",
    "total_assets",
    "long_term_debt",
    "total_current_assets",
    "total_current_liabilities",
    "total_gross_profit",
    "total_revenue",
)

_ALTMAN_CRITICAL_FIELDS: tuple[str, ...] = (
    "total_current_assets",
    "total_current_liabilities",
    "retained_earnings",
    "total_assets",
    "total_liabilities",
    "total_operating_income",
    "total_revenue",
)


def is_financial_sic(sic: str) -> bool:
    """Sector financiero/seguros por SIC: 6000-6499 (banca/ahorro/crédito,
    brokers, seguros) y 6700-6799 (holdings y oficinas de inversión).
    Altman Z y Deuda/Equity no aplican a estos sectores.
    """
    value = str(sic or "").strip()
    if not value.isdigit():
        return False
    code = int(value)
    return 6000 <= code <= 6499 or 6700 <= code <= 6799


MASKED_BANK_KEYS = ("altman_z_score", "z_score", "debt_to_equity", "current_ratio", "total_debt")


def mask_bank_fields(data: dict, sic: str) -> dict:
    """Enmascara métricas sin sentido para banca/seguros en payloads LLM.

    Los endpoints REST (/scoring, /ratios, /valuation) NO usan esto: devuelven
    datos reales para tools deterministas y auditoría. Solo los payloads que
    van al LLM (tribunal) se enmascaran para no contaminar su juicio.

    Altman y z_score quedan None (los bancos no se evalúan con estas métricas;
    el dominio bancario tiene métricas propias en bank_metrics.py).
    """
    if not is_financial_sic(sic):
        return data
    masked = dict(data)
    for key in MASKED_BANK_KEYS:
        if key in masked:
            if key in ("altman_z_score", "z_score"):
                masked[key] = None
            else:
                masked[key] = "N/A - Banking Sector Exception"
    return masked


def _finite(value: Any) -> float | None:
    """Sanea un valor XBRL a float finito o None."""
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result):
        return None
    return result


def _shares(period: dict[str, Any]) -> float | None:
    return _finite(
        period.get("weighted_ave_diluted_shares_os") or period.get("weighted_ave_basic_shares_os")
    )


def calculate_piotroski_f_score(
    current_period: dict[str, Any],
    previous_period: dict[str, Any],
) -> int | None:
    """F-Score de 0 a 9 sumando condiciones verdaderas (rentabilidad,
    apalancamiento/liquidez, eficiencia). None si faltan datos críticos.
    """
    cur = {field: _finite(current_period.get(field)) for field in _PIOTROSKI_CRITICAL_FIELDS}
    prev = {field: _finite(previous_period.get(field)) for field in _PIOTROSKI_CRITICAL_FIELDS}
    cur["shares_outstanding"] = _shares(current_period)
    prev["shares_outstanding"] = _shares(previous_period)
    if any(v is None for v in (*cur.values(), *prev.values())):
        return None

    roa_cur = _div(cur["net_income"], cur["total_assets"])
    roa_prev = _div(prev["net_income"], prev["total_assets"])
    cr_cur = _div(cur["total_current_assets"], cur["total_current_liabilities"])
    cr_prev = _div(prev["total_current_assets"], prev["total_current_liabilities"])
    gm_cur = _div(cur["total_gross_profit"], cur["total_revenue"])
    gm_prev = _div(prev["total_gross_profit"], prev["total_revenue"])
    at_cur = _div(cur["total_revenue"], cur["total_assets"])
    at_prev = _div(prev["total_revenue"], prev["total_assets"])

    score = 0
    # Rentabilidad
    score += int((cur["net_income"] or 0) > 0)
    score += int((cur["net_cash_from_operating_activities"] or 0) > 0)
    score += int((roa_cur or -math.inf) > (roa_prev or -math.inf))
    score += int(
        (cur["net_cash_from_operating_activities"] or -math.inf) > (cur["net_income"] or -math.inf)
    )
    # Apalancamiento/Liquidez
    score += int((cur["long_term_debt"] or 0) < (prev["long_term_debt"] or 0))
    score += int((cr_cur or -math.inf) > (cr_prev or -math.inf))
    score += int((cur["shares_outstanding"] or 0) <= (prev["shares_outstanding"] or 0))
    # Eficiencia
    score += int((gm_cur or -math.inf) > (gm_prev or -math.inf))
    score += int((at_cur or -math.inf) > (at_prev or -math.inf))
    return score


def calculate_altman_z_score(
    statement: dict[str, Any],
    market_cap: float | None,
) -> float | None:
    """Z-Score público no financiero:
    Z = 1.2(X1) + 1.4(X2) + 3.3(X3) + 0.6(X4) + 1.0(X5).
    None si falta cualquier componente o el market cap es inválido.
    """
    values = {field: _finite(statement.get(field)) for field in _ALTMAN_CRITICAL_FIELDS}
    mcap = _finite(market_cap)
    if any(v is None for v in values.values()) or mcap is None or mcap <= 0:
        return None

    x1 = _div(
        (values["total_current_assets"] or 0) - (values["total_current_liabilities"] or 0),
        values["total_assets"],
    )
    x2 = _div(values["retained_earnings"], values["total_assets"])
    x3 = _div(values["total_operating_income"], values["total_assets"])
    x4 = _div(mcap, values["total_liabilities"])
    x5 = _div(values["total_revenue"], values["total_assets"])
    if x1 is None or x2 is None or x3 is None or x4 is None or x5 is None:
        return None
    return round(1.2 * x1 + 1.4 * x2 + 3.3 * x3 + 0.6 * x4 + 1.0 * x5, 6)


def missing_critical_fields(statement: dict[str, Any]) -> list[str]:
    """Campos críticos (Piotroski y Altman) ausentes o no finitos en el dict.

    Fuente única para que las herramientas que devuelven None puedan explicar
    por qué — hallazgo del dogfood F52: trends era mudo sobre sus Nones.
    """

    def finite(value: Any) -> bool:
        return (
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        )

    return sorted(
        field
        for field in (*_PIOTROSKI_CRITICAL_FIELDS, *_ALTMAN_CRITICAL_FIELDS)
        if not finite(statement.get(field))
    )


def altman_zone(z_score: float | None) -> str | None:
    """Zona de riesgo: safe (>2.99), grey (1.81-2.99), distress (<1.81)."""
    if z_score is None:
        return None
    if z_score > 2.99:
        return "safe"
    if z_score < 1.81:
        return "distress"
    return "grey"


@dataclass(frozen=True)
class ScoringSnapshot:
    period_end: Any
    previous_period_end: Any | None
    current: dict[str, Any]
    previous: dict[str, Any]
    market_cap: float | None


def _sum_flow_dicts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Suma keys numéricas de flujos (income/cash); shares del periodo más reciente."""
    summed: dict[str, Any] = {}
    for row in rows:
        for key, value in row.items():
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and key not in ("weighted_ave_diluted_shares_os", "weighted_ave_basic_shares_os")
            ):
                summed[key] = float(summed.get(key, 0.0)) + float(value)
            elif key not in summed:
                summed[key] = value
    return summed


def _merge_ttm(statements: Any, period_ends: list[Any]) -> dict[str, Any] | None:
    income_rows: list[dict[str, Any]] = []
    cash_rows: list[dict[str, Any]] = []
    for period_end in period_ends:
        income = statements.filter(period_end=period_end, statement_type="income").first()
        cash = statements.filter(period_end=period_end, statement_type="cash").first()
        if income is None or cash is None:
            return None
        income_rows.append(income.data)
        cash_rows.append(cash.data)
    balance = statements.filter(period_end=period_ends[0], statement_type="balance").first()
    if balance is None:
        return None
    merged = dict(balance.data)
    merged.update(_sum_flow_dicts(income_rows))
    merged.update(_sum_flow_dicts(cash_rows))
    return merged


def _ttm_snapshot(company: Any) -> ScoringSnapshot | None:
    """Reconstruye dos TTM (últimos 4 y 4 previos) cuando no hay anuales completos."""
    statements = Statement.objects.filter(company=company)
    period_ends = sorted(set(statements.values_list("period_end", flat=True)), reverse=True)
    if len(period_ends) < 8:
        return None
    current = _merge_ttm(statements, period_ends[:4])
    previous = _merge_ttm(statements, period_ends[4:8])
    if current is None or previous is None:
        return None
    latest_price = DailyPrice.objects.filter(company=company).order_by("-trade_date").first()
    shares = current.get("weighted_ave_diluted_shares_os") or current.get(
        "weighted_ave_basic_shares_os"
    )
    mcap = market_cap(
        latest_price.close if latest_price is not None else None,
        float(shares) if shares is not None else None,
    )
    return ScoringSnapshot(
        period_end=period_ends[0],
        previous_period_end=period_ends[4],
        current=current,
        previous=previous,
        market_cap=mcap,
    )


def scoring_snapshot(company: Any) -> ScoringSnapshot | None:
    """Últimos dos anuales completos + market cap. Fallback TTM trimestral."""
    statements = Statement.objects.filter(company=company)
    common = common_periods(statements.filter(fiscal_period="FY"))
    if not common:
        return _ttm_snapshot(company)
    period_end = common[-1]
    previous_period_end = common[-2] if len(common) > 1 else None

    def merged(period: Any) -> dict[str, Any]:
        income = statements.get(period_end=period, statement_type="income").data
        balance = statements.get(period_end=period, statement_type="balance").data
        cash = statements.get(period_end=period, statement_type="cash").data
        return {**balance, **income, **cash}

    current = merged(period_end)
    previous = merged(previous_period_end) if previous_period_end is not None else {}

    latest_price = DailyPrice.objects.filter(company=company).order_by("-trade_date").first()
    shares = current.get("weighted_ave_diluted_shares_os") or current.get(
        "weighted_ave_basic_shares_os"
    )
    mcap = market_cap(
        latest_price.close if latest_price is not None else None,
        float(shares) if shares is not None else None,
    )
    return ScoringSnapshot(
        period_end=period_end,
        previous_period_end=previous_period_end,
        current=current,
        previous=previous,
        market_cap=mcap,
    )
