"""Sesiones de mercado y corte point-in-time de una señal."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from apps.market.models import DailyPrice

SPY_TICKER = "SPY"
# Proxy conservador del cierre de EE. UU. en UTC (16:00 ET ≈ 20:00/21:00 UTC).
CLOSE_UTC_HOUR = 21


def last_session_on_or_before(day: date) -> date | None:
    """Última sesión SPY con cierre en `day` o antes."""
    return (
        DailyPrice.objects.filter(company__ticker=SPY_TICKER, trade_date__lte=day)
        .order_by("-trade_date")
        .values_list("trade_date", flat=True)
        .first()
    )


def first_session_on_or_after(day: date) -> date | None:
    """Primera sesión SPY en `day` o después."""
    return (
        DailyPrice.objects.filter(company__ticker=SPY_TICKER, trade_date__gte=day)
        .order_by("trade_date")
        .values_list("trade_date", flat=True)
        .first()
    )


def signal_session(created_at: Any) -> date:
    """Sesión cuyo cierre ya se conocía cuando se emitió el veredicto.

    Antes del proxy de cierre, la señal solo podía conocer el cierre anterior;
    después, el cierre del mismo día. Si no hay calendario SPY, cae a la fecha
    del veredicto (fallback explícito, no silencioso en producción).
    """
    if isinstance(created_at, datetime):
        day = created_at.date()
        before_close = created_at.hour < CLOSE_UTC_HOUR
    else:
        day = created_at
        before_close = False
    if before_close:
        return last_session_on_or_before(day - timedelta(days=1)) or day
    return last_session_on_or_before(day) or day
