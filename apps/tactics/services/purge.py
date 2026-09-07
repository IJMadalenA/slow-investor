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
    for blueprint in doomed:
        ticker = blueprint.outcome.verdict.company.ticker
        if blueprint.broker_order_id is not None:
            try:
                svc.cancel_order(blueprint.broker_order_id)
            except APIError as exc:
                if 404 not in (getattr(exc, "code", None), getattr(exc, "status_code", None)):
                    # aislamiento L3-1: un fallo de broker no bloquea el resto
                    # del cementerio — la póliza queda PLACED y el re-run
                    # idempotente la reintenta. Jamás se marca local lo que
                    # sigue viva en el broker (huérfano GTC cazador).
                    from apps.broker import events as broker_events

                    broker_events.record_error(
                        company=blueprint.outcome.verdict.company,
                        ticker=ticker,
                        blueprint_id=blueprint.pk,
                        step="purge_cancel",
                        exc=exc,
                    )
                    stats["skipped"] += 1
                    continue
                # 404: ya muerta en el broker = idempotencia de la purga
            time.sleep(CANCEL_PACE_SECONDS)
        with transaction.atomic():
            blueprint.order_status = TradeBlueprint.OrderStatus.CANCELLED
            blueprint.last_synced_at = dj_timezone.now()
            blueprint.save(update_fields=["order_status", "last_synced_at", "updated_at"])
        stats["cancelled"] += 1
        logger.info("purga cementerio: %s cancelada (%s)", ticker, blueprint.pk)

    companies = ", ".join(
        dict.fromkeys(
            blueprint.outcome.verdict.company.ticker
            for blueprint in TradeBlueprint.objects.filter(
                status=TradeBlueprint.Status.RESTING,
                order_status=TradeBlueprint.OrderStatus.CANCELLED,
            ).select_related("outcome__verdict__company")[:20]
        )
    )
    SystemEvent.objects.create(
        kind=SystemEvent.Kind.TACTICS,
        message=(
            f"Purga del cementerio (Reapertura Táctica): {stats['cancelled']} "
            f"órdenes RESTING imposibles canceladas ({companies})"
        ),
        payload={"cancelled": stats["cancelled"], "found": stats["found"]},
    )
    return stats
