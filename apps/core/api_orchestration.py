"""Endpoints de orquestación n8n (entrega al orquestador).

POST finos que invocan EXACTAMENTE los mismos servicios que los comandos
CLI (vía única): el comando queda como vía de operación manual, el endpoint
como vía de disparo programado. Sin auth: red interna Docker, igual que el
resto de endpoints de operación. Cada respuesta es stats JSON puro que el
workflow consolida en Telegram.
"""

from __future__ import annotations

from ninja import Router
from ninja.errors import HttpError

from apps.core.services.alerts import send_telegram_alert
from apps.fundamentals.services.intrinsic import run_anchor_ingestion
from apps.supply_chain.services import discovery
from apps.supply_chain.services.inflections import run_prudence_monitor
from apps.tactics.services import blueprint as blueprint_svc

router = Router(tags=["orchestration"])


@router.post("/fundamentals/ingest-anchors")
def ingest_anchors(request):
    """Anclas intrínsecas del universo vigilado (F59). Chain-start WF 11.

    Telegram solo si hay anclas nuevas (silencio doctrinal: sin novedad,
    sin mensaje — el dedup y la cadencia semanal evitan spam).
    """
    try:
        stats = run_anchor_ingestion(limit=25)
    except Exception as exc:
        raise HttpError(500, f"ingesta de anclas falló: {exc}") from None
    if stats["computed"]:
        send_telegram_alert(
            f"⚓ ANCLAS · {stats['computed']} calculadas, {stats['failed']} sin ancla, "
            f"{stats['skipped']} vigentes"
        )
    return stats


@router.post("/tactics/generate-blueprints")
def generate_blueprints(request):
    """Blueprints Risk-First para veredictos BUY vigentes (F58).

    Telegram solo si hay blueprints nuevos. Los abortos con 'falta de ancla'
    son protección del capital, no errores: se reportan como conteo.
    """
    try:
        stats = blueprint_svc.run_blueprint_engine()
    except Exception as exc:
        raise HttpError(500, f"generación de blueprints falló: {exc}") from None
    if stats["generated"] or stats["stale"]:
        send_telegram_alert(
            f"📐 TÁCTICA · {stats['generated']} blueprints generados, "
            f"{stats['aborted']} abortados (sin margen de seguridad), "
            f"{stats['stale']} obsoletos, {stats['skipped']} vigentes"
        )
    return stats


@router.post("/supply-chain/process-discovery")
def process_discovery(request):
    """Cola de descubrimiento con cap duro (F57-C)."""
    try:
        return discovery.process_discovery_queue(limit=discovery.DISCOVERY_RUN_CAP)
    except Exception as exc:
        raise HttpError(500, f"procesado de discovery falló: {exc}") from None


@router.post("/supply-chain/prudence-monitor")
def prudence_monitor(request):
    """Monitor de prudencia: inflexiones + scorecard guard (F57-B)."""
    try:
        return run_prudence_monitor()
    except Exception as exc:
        raise HttpError(500, f"monitor de prudencia falló: {exc}") from None
