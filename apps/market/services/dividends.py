"""Columna vertebral de dividendos (Fase 45): historial, racha y payout.

Fuente: obb.equity.fundamental.historical_dividends con provider="yfinance"
SIEMPRE explícito — la prioridad por defecto de openbb empieza por fmp
(nuestro tier muerto 403). Amounts split-adjusted por fecha ex-dividendo.

Analítica determinista sobre DB: totales por año calendario, años
consecutivos de subida (el año EN CURSO se excluye del juicio: un pago
anual irregular no es un recorte), payout sobre EPS del último FY y
etiqueta estilo aristócratas. Nunca lanza por datos sucios.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from apps.core.services.client import fetch_cached
from apps.core.services.json import to_json_safe
from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.market.models import DividendPayment

logger = logging.getLogger(__name__)

CACHE_TTL = 3 * 86_400


def _obb_fetch(symbol: str) -> list[dict[str, Any]]:
    from openbb import obb

    try:
        result = obb.equity.fundamental.dividends(  # ty: ignore[unresolved-attribute]
            symbol=symbol,
            start_date=(date.today() - timedelta(days=365 * 60)).isoformat(),
            provider="yfinance",
        )
    except Exception as exc:
        # Empresa sin dividendo: "no data" es respuesta determinista del
        # proveedor, no fallo transitorio — reintentar 3x es quemar red.
        if "No dividend data" in str(exc) or "EmptyDataError" in type(exc).__name__:
            return []
        raise
    return [to_json_safe(dict(item)) for item in (result.results or [])]


def fetch_dividends(
    ticker: str, *, fetcher: Callable[[], list[dict[str, Any]]] | None = None
) -> list[dict[str, Any]]:
    """Historial de pagos {ex_date, amount}. Cacheado 3 días."""
    symbol = ticker.upper()
    raw = fetch_cached(
        f"openbb:dividends:{symbol}",
        fetcher or (lambda: _obb_fetch(symbol)),
        ttl=CACHE_TTL,
    )
    return [dict(item) for item in raw] if raw else []


def ingest_dividends(
    ticker: str, *, fetcher: Callable[[], list[dict[str, Any]]] | None = None
) -> tuple[int, int]:
    """Upsert de pagos por (company, ex_date). Devuelve (created, updated)."""
    symbol = ticker.upper().strip()
    company, _ = Company.objects.get_or_create(ticker=symbol)
    created = updated = 0
    for item in fetch_dividends(symbol, fetcher=fetcher):
        raw_date = item.get("ex_dividend_date")
        if isinstance(raw_date, str):
            try:
                ex_date = date.fromisoformat(raw_date[:10])
            except ValueError:
                continue
        elif isinstance(raw_date, date):
            ex_date = raw_date
        else:
            continue
        amount = item.get("amount")
        # Defensa en frontera: filas corruptas del proveedor no entran a DB.
        if not isinstance(amount, (int, float)) or float(amount) <= 0:
            continue
        _, was_created = DividendPayment.objects.update_or_create(
            company=company,
            ex_date=ex_date,
            defaults={"amount": float(amount)},
        )
        if was_created:
            created += 1
        else:
            updated += 1
    return created, updated


def annual_totals(company: Company) -> dict[int, float]:
    """Suma de amounts por año calendario (año en curso incluido, marcado aparte)."""
    totals: dict[int, float] = defaultdict(float)
    qs = DividendPayment.objects.filter(company=company).values_list("ex_date", "amount")
    for ex_date, amount in qs:
        totals[ex_date.year] += float(amount)
    return dict(totals)


def streak_years(totals: dict[int, float], current_year: int) -> int:
    """Años consecutivos de crecimiento terminando en el último año COMPLETO.

    El año en curso se excluye del juicio (pagos aún incompletos). Un año
    sin pagos o una bajada cortan la racha. Con <2 años completos: 0.
    """
    complete = sorted(y for y in totals if y < current_year)
    if len(complete) < 2:
        return 0
    streak = 0
    for i in range(len(complete) - 1, 0, -1):
        year, prev_year = complete[i], complete[i] - 1
        if complete[i - 1] != prev_year:
            break  # hueco: un año sin pagos rompe la continuidad
        if totals[year] <= totals[prev_year]:
            break
        streak += 1
    return streak


def payout_ratio(company: Company) -> float | None:
    """DPS últimos 365d ÷ diluted_eps último FY. None si falta o EPS ≤ 0."""
    since = date.today() - timedelta(days=365)
    dps = DividendPayment.objects.filter(company=company, ex_date__gte=since).values_list(
        "amount", flat=True
    )
    total_dps = sum(float(a) for a in dps)
    income = (
        Statement.objects.filter(company=company, statement_type="income", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    eps = None
    if income and isinstance(income.data, dict):
        raw = income.data.get("diluted_eps") or income.data.get("basic_eps")
        if isinstance(raw, (int, float)):
            eps = float(raw)
    if eps is None or eps <= 0 or total_dps <= 0:
        return None
    return round(total_dps / eps, 4)


def dividend_label(streak: int) -> str:
    if streak >= 50:
        return "Dividend King"
    if streak >= 25:
        return "Aristócrata"
    if streak >= 10:
        return "Grower 10y"
    if streak >= 5:
        return "Grower 5y"
    if streak > 0:
        return "Novato"
    return "Sin racha"


def dividend_profile(company: Company) -> dict[str, Any]:
    """Perfil determinista completo. 'sin dividendo' si no hay filas en DB.

    Nota: `annual_totals` incluye el año EN CURSO con sus pagos parciales
    (dato real, no año cerrado). El juicio de racha/recorte usa solo años
    completos vía `streak_years`.
    """
    today = date.today()
    totals = annual_totals(company)
    if not totals:
        return {
            "ticker": company.ticker,
            "has_dividend": False,
            "streak_years": 0,
            "label": "Sin dividendo",
            "annual_totals": {},
            "last_vs_prev_pct": None,
            "payout_ratio": None,
        }
    streak = streak_years(totals, today.year)
    complete = sorted(y for y in totals if y < today.year)
    last_vs_prev = None
    if len(complete) >= 2:
        prev_total, last_total = totals[complete[-2]], totals[complete[-1]]
        last_vs_prev = round((last_total - prev_total) / prev_total, 4)
    return {
        "ticker": company.ticker,
        "has_dividend": True,
        "streak_years": streak,
        "label": dividend_label(streak),
        "annual_totals": {str(y): round(v, 6) for y, v in sorted(totals.items())},
        "last_vs_prev_pct": last_vs_prev,
        "payout_ratio": payout_ratio(company),
    }


def dividend_note(ticker: str) -> str:
    """Línea DIVIDENDOS para el contexto del Quant (F45). Vacía sin ticker."""
    company = Company.objects.filter(ticker=ticker.strip().upper()).first()
    if company is None:
        return ""
    profile = dividend_profile(company)
    if not profile["has_dividend"]:
        return "DIVIDENDOS: sin dividendo registrado."
    parts = [f"{profile['streak_years']} años consecutivos de subida", profile["label"]]
    if profile["payout_ratio"] is not None:
        parts.append(f"payout {profile['payout_ratio'] * 100:.0f}%")
    if profile["last_vs_prev_pct"] is not None:
        parts.append(f"último año completo {profile['last_vs_prev_pct'] * 100:+.1f}% vs anterior")
    return "DIVIDENDOS: " + " · ".join(parts) + "."
