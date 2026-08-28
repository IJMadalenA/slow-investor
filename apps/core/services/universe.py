"""Universo activo de ingesta (F53/F56.e.9): quién merece datos frescos.

Unión deduplicada de 4 fuentes — superconjunto de la watchlist del monitor:
1. watchlist.json manual U posiciones ACTIVAS U BUY-veredictos recientes
   (reuso de build_watchlist).
2. Empresas con CUALQUIER veredicto <180d (los SELL también merecen datos
   frescos para re-deliberación).
3. Supervivientes del sweep semántico <90d (joyas small-caps del radar).

Nunca lanza: fuente caída → se omite con warning.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from django.utils import timezone

logger = logging.getLogger(__name__)


def active_universe() -> dict[str, Any]:
    """Set deduplicado de tickers a ingestar diariamente. Nunca lanza."""
    from apps.core.services.margin_watch import build_watchlist
    from apps.filings.models import Company
    from apps.market.models import SweepSurvivor

    now = timezone.now()
    watched: set[str] = set()
    sources: dict[str, int] = {}

    try:
        base = build_watchlist()
        watched |= base
        sources["watchlist_posiciones_buys"] = len(base)
    except Exception:
        logger.warning("build_watchlist falló — fuente omitida", exc_info=True)

    try:
        verdict_since = now - timedelta(days=180)
        verdict_tickers = set(
            Company.objects.filter(tribunal_verdicts__created_at__gte=verdict_since).values_list(
                "ticker", flat=True
            )
        )
        watched |= verdict_tickers
        sources["verdicts_180d"] = len(verdict_tickers)
    except Exception:
        logger.warning("fuente veredictos falló", exc_info=True)

    try:
        sweep_since = (now - timedelta(days=90)).date()
        sweep_tickers = set(
            SweepSurvivor.objects.filter(swept_at__gte=sweep_since).values_list(
                "company__ticker", flat=True
            )
        )
        watched |= sweep_tickers
        sources["sweep_90d"] = len(sweep_tickers)
    except Exception:
        logger.warning("fuente sweep falló", exc_info=True)

    return {"tickers": sorted(watched), "sources": sources, "total": len(watched)}
