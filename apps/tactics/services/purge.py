"""Purga del cementerio (Reapertura Táctica 2026-09-07).

Decreto del operador: las RESTING imposibles (LIMITs a 70-500% del mercado
que el viejo subsuelo FV-3xATR fabricó) mueren. Cancel-then-mark: primero el
broker (tolerante a 404 — ya muerta = idempotencia), después el epitafo
local. Pacing 0.3s entre cancels: anti-429 preventivo; si el broker estrangula
igualmente, el comando muere en voz alta (el re-run idempotente lo reanuda).
"""

from __future__ import annotations

import logging
import time

from alpaca.common.exceptions import APIError
from django.db import transaction
from django.utils import timezone as dj_timezone

from apps.broker.alpaca_service import AlpacaService
from apps.core.models import SystemEvent
from apps.tactics.models import TradeBlueprint

logger = logging.getLogger(__name__)

CANCEL_PACE_SECONDS = 0.3  # anti-429 preventivo entre cancels del broker


def _is_429(exc: Exception) -> bool:
    """El estrangulamiento del broker muere en voz alta (doctrina anti-429):
    el pacing preventivo debió evitarlo; si llega, la corrida aborta y el
    re-run idempotente la reanuda."""
    code = getattr(exc, "code", None)
    status = getattr(exc, "status_code", None)
    if 429 in (code, status):
        return True
    return "429" in str(exc)


def _isolate_cancel_failure(
    blueprint: TradeBlueprint, ticker: str, exc: Exception, stats: dict[str, int]
) -> None:
    """Aislamiento L3-1: un fallo de broker no bloquea el resto del cementerio
    — la póliza queda PLACED y el re-run idempotente la reintenta. Jamás se
    marca local lo que sigue viva en el broker (huérfano GTC cazador)."""
    from apps.broker import events as broker_events

    broker_events.record_error(
        company=blueprint.outcome.verdict.company,
        ticker=ticker,
        blueprint_id=blueprint.pk,
        step="purge_cancel",
        exc=exc,
    )
    stats["skipped"] += 1


def purge_resting_traps(*, dry_run: bool = False) -> dict[str, int]:
    """Aniquila las RESTING colocadas (órdenes GTC inalcanzables en el broker).

    Alcance exacto: status=RESTING y order_status=PLACED. Quedan fuera las
    intenciones vivas (GENERATED del día), las FILLED (dinero real) y el
    limbo OCO (asunto del re-escudo). Devuelve stats; cada cancel es
    idempotente (404 = ya muerta en el broker).
    """
    doomed = TradeBlueprint.objects.filter(
        status=TradeBlueprint.Status.RESTING,
        order_status=TradeBlueprint.OrderStatus.PLACED,
    ).select_related("outcome__verdict__company")

    stats: dict[str, int] = {"found": doomed.count(), "cancelled": 0, "skipped": 0}
    if dry_run:
        for blueprint in doomed:
            ticker = blueprint.outcome.verdict.company.ticker
            print(f"[dry-run] {ticker} limit={blueprint.limit_price}")
        return stats

    svc = AlpacaService()
    purged_tickers: list[str] = []
    for blueprint in doomed:
        ticker = blueprint.outcome.verdict.company.ticker
        if blueprint.broker_order_id is not None:
            try:
                svc.cancel_order(blueprint.broker_order_id)
            except APIError as exc:
                if _is_429(exc):
                    raise
                if 404 not in (getattr(exc, "code", None), getattr(exc, "status_code", None)):
                    _isolate_cancel_failure(blueprint, ticker, exc, stats)
                    continue
                # 404: ya muerta en el broker = idempotencia de la purga
            except Exception as exc:
                if _is_429(exc):
                    raise
                # el sangrado del broker no siempre viaja como APIError
                # (red, protocolo) — mismo aislamiento, mismo re-run idempotente
                _isolate_cancel_failure(blueprint, ticker, exc, stats)
                continue
            time.sleep(CANCEL_PACE_SECONDS)
        with transaction.atomic():
            blueprint.order_status = TradeBlueprint.OrderStatus.CANCELLED
            blueprint.last_synced_at = dj_timezone.now()
            blueprint.save(update_fields=["order_status", "last_synced_at", "updated_at"])
        stats["cancelled"] += 1
        purged_tickers.append(ticker)
        logger.info("purga cementerio: %s cancelada (%s)", ticker, blueprint.pk)

    # Sello de higiene (auditoría L1/L2): el evento nace SOLO si la corrida
    # canceló algo, y la lista de empresas refleja EXCLUSIVAMENTE esta
    # corrida — jamás arqueología del DB (estados CANCELLED de otras eras).
    if stats["cancelled"] > 0:
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.TACTICS,
            message=(
                f"Purga del cementerio (Reapertura Táctica): {stats['cancelled']} "
                f"órdenes RESTING imposibles canceladas "
                f"({', '.join(purged_tickers[:20])})"
            ),
            payload={
                "cancelled": stats["cancelled"],
                "found": stats["found"],
                "skipped": stats["skipped"],
                "tickers": purged_tickers,
            },
        )
    return stats
