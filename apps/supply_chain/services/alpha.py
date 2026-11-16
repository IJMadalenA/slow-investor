"""Medición de alpha contra SPY (benchmark oficial desde 2026-11-16)."""

from __future__ import annotations

import random
import statistics
from datetime import date, timedelta
from typing import Any

from apps.market.models import DailyPrice

SPY_TICKER = "SPY"
BASE_TOLERANCE_DAYS = 7


def price_on_date(
    ticker: str,
    target: date,
    tolerance: int = BASE_TOLERANCE_DAYS,
    *,
    allow_future: bool = True,
) -> tuple[date, float] | None:
    """Precio y fecha realmente usados; ambos extremos deben ser auditables."""
    end = target + timedelta(days=tolerance) if allow_future else target
    rows = (
        DailyPrice.objects.filter(
            company__ticker=ticker,
            trade_date__range=(target - timedelta(days=tolerance), end),
        )
        .exclude(close=0)
        .order_by("trade_date")
        .values("trade_date", "adj_close", "close")
    )
    best: tuple[date, float] | None = None
    for row in rows:
        price = row["adj_close"] if row["adj_close"] is not None else row["close"]
        if price is None or price <= 0:
            continue
        if best is None or abs((row["trade_date"] - target).days) < abs((best[0] - target).days):
            best = (row["trade_date"], float(price))
    return best


def price_on(
    ticker: str,
    target: date,
    tolerance: int = BASE_TOLERANCE_DAYS,
    *,
    allow_future: bool = True,
) -> float | None:
    best = price_on_date(ticker, target, tolerance, allow_future=allow_future)
    return best[1] if best else None


def spy_return(start: date, end: date) -> float | None:
    # El base no puede mirar al futuro: el veredicto se emite con el cierre
    # conocido en ese momento. El final sí admite la sesión más cercana.
    base = price_on_date(SPY_TICKER, start, allow_future=False)
    final = price_on_date(SPY_TICKER, end)
    if base is None or final is None or final[1] <= 0:
        return None
    return final[1] / base[1] - 1


def spy_return_exact(start_date: date, end_date: date) -> float | None:
    """Retorno SPY en las mismas fechas que el ticker (sin ventana tolerante)."""
    base = price_on_date(SPY_TICKER, start_date, tolerance=0)
    final = price_on_date(SPY_TICKER, end_date, tolerance=0)
    if base is None or final is None or base[1] <= 0:
        return None
    return final[1] / base[1] - 1


def spy_regime(as_of: date) -> str | None:
    """Régimen SPY: close actual por encima o debajo de su media de 200 sesiones."""
    rows = list(
        DailyPrice.objects.filter(company__ticker=SPY_TICKER, trade_date__lte=as_of)
        .order_by("-trade_date")
        .values("adj_close", "close")[:200]
    )
    if len(rows) < 200:
        return None
    prices = [
        float(row["adj_close"] if row["adj_close"] is not None else row["close"])
        for row in rows
        if (row["adj_close"] is not None or row["close"] is not None)
    ]
    if len(prices) < 200:
        return None
    return "risk_on" if prices[0] > sum(prices) / len(prices) else "risk_off"


def sessions_after(start: date, sessions: int) -> date | None:
    """Fecha de la sesión N después de start, usando el calendario SPY.

    Si `start` no es sesión (fin de semana/festivo), la primera sesión
    posterior cuenta como sesión 1, no como sesión 0.
    """
    dates = list(
        DailyPrice.objects.filter(company__ticker=SPY_TICKER, trade_date__gte=start)
        .order_by("trade_date")
        .values_list("trade_date", flat=True)[: sessions + 2]
    )
    if not dates:
        return None
    offset = 0 if dates[0] == start else -1
    index = sessions + offset
    return dates[index] if 0 <= index < len(dates) else None


def bootstrap_ci(values: list[float], *, n: int = 2000, seed: int = 7) -> tuple[float, float]:
    if not values:
        return (0.0, 0.0)
    rng = random.Random(seed)
    medians = [statistics.median(rng.choices(values, k=len(values))) for _ in range(n)]
    medians.sort()
    return (medians[int(n * 0.025)], medians[int(n * 0.975)])


def summarize(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "mean": None, "median": None, "ci_low": None, "ci_high": None}
    low, high = bootstrap_ci(values)
    return {
        "n": len(values),
        "mean": round(statistics.mean(values), 2),
        "median": round(statistics.median(values), 2),
        "ci_low": round(low, 2),
        "ci_high": round(high, 2),
    }
