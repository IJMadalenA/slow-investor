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

import json
import logging
from datetime import timedelta
from typing import Any

from django.utils import timezone

logger = logging.getLogger(__name__)


def active_universe() -> dict[str, Any]:
    """Set deduplicado de tickers a ingestar diariamente. Nunca lanza."""
    from apps.filings.models import Company
    from apps.market.models import SweepSurvivor

    now = timezone.now()
    watched: set[str] = set()
    sources: dict[str, int] = {}

    try:
        # F62: manual + posiciones sin la componente de veredictos — el nivel
        # de candidatura lo decide la fuente 2 (BUY/STRONG_BUY last-wins).
        # build_watchlist (margin watch) incluye SPECULATIVE_BUY a propósito:
        # más vigilancia no cuesta ingesta, pero aquí sí.
        from apps.core.services.margin_watch import WATCHLIST_PATH
        from apps.portfolio.models import Position

        manual_and_positions: set[str] = set()
        manual_and_positions |= {
            str(t).upper()
            for t in json.loads(WATCHLIST_PATH.read_text(encoding="utf-8")).get("tickers", [])
        }
        manual_and_positions |= set(
            Position.objects.filter(status=Position.Status.ACTIVE).values_list(
                "company__ticker", flat=True
            )
        )
        watched |= manual_and_positions
        sources["watchlist_posiciones_buys"] = len(manual_and_positions)
    except Exception:
        logger.warning("fuente watchlist/posiciones falló — fuente omitida", exc_info=True)

    try:
        verdict_since = now - timedelta(days=180)
        # F62 (resolución del operador): la ingesta diaria es para CANDIDATOS
        # fuertes. Last-wins por empresa con nivel BUY/STRONG_BUY: un SELL o
        # SPECULATIVE_BUY más reciente expulsa (los exploratorios quedan para
        # outcome tracking, no para ingesta diaria). CUALQUIER nivel era lo
        # que explotó el universo 38→931 con el sweep del 02-09.
        from apps.supply_chain.services.tribunal import BUY_LEVELS_STRONG

        latest: dict[int, tuple[str, str]] = {}
        for row in (
            Company.objects.filter(tribunal_verdicts__created_at__gte=verdict_since)
            .order_by("tribunal_verdicts__created_at")
            .values("id", "ticker", "tribunal_verdicts__verdict")
        ):
            latest[row["id"]] = (row["ticker"], row["tribunal_verdicts__verdict"])
        verdict_tickers = {
            ticker for ticker, verdict in latest.values() if verdict in BUY_LEVELS_STRONG
        }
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
