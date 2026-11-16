"""Memoria del Tribunal (Fase 36): persistencia y consulta de veredictos.

Un solo punto de escritura para los cuatro comandos que ejecutan
run_tribunal (hunt, monitor, evaluate, calibrate). Un fallo de
persistencia nunca tumba una corrida ya completada: se registra y sigue.
"""

from __future__ import annotations

import logging

from django.db import transaction

from apps.core.services.ranking import COST_PER_TICKER
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services.tribunal import TribunalResult

logger = logging.getLogger(__name__)


def record_verdict(
    result: TribunalResult, *, source: str, duration_ms: int | None = None
) -> TribunalVerdict | None:
    """Persiste un veredicto exitoso del Tribunal. Nunca lanza."""
    try:
        from apps.filings.models import Company

        with transaction.atomic():
            company = Company.objects.get_or_create(ticker=result.ticker)[0]
            row = TribunalVerdict.objects.create(
                company=company,
                source=source,
                verdict=result.verdict,
                rationale=result.rationale,
                quant_report=result.quant,
                supply_report=result.supply,
                geopolitical_report=result.geopolitical,
                devil_report=result.devil,
                model=result.model or "",
                confidence=result.confidence,
                prompt_version=result.prompt_version,
                estimated_cost=result.estimated_cost or COST_PER_TICKER,
                grounding_score=result.grounding_score,
                duration_ms=duration_ms,
            )
        logger.info("%s - Veredicto registrado (%s)", result.ticker, source)
        return row
    except Exception as exc:
        logger.error("%s - No se pudo registrar el veredicto: %s", result.ticker, exc)
        return None


def latest_verdict(ticker: str) -> TribunalVerdict | None:
    """Último veredicto persistido para un ticker, o None si no hay historial."""
    from apps.filings.models import Company

    company = Company.objects.filter(ticker=ticker.upper()).first()
    if company is None:
        return None
    return (
        TribunalVerdict.objects.filter(company=company)
        .exclude(source__startswith="experiment:")
        .first()
    )


def verdict_history(ticker: str, *, limit: int = 20) -> list[TribunalVerdict]:
    """Historial de veredictos, el más reciente primero."""
    from apps.filings.models import Company

    company = Company.objects.filter(ticker=ticker.upper()).first()
    if company is None:
        return []
    return list(
        TribunalVerdict.objects.filter(company=company)
        .exclude(source__startswith="experiment:")
        .order_by("-created_at")[:limit]
    )
