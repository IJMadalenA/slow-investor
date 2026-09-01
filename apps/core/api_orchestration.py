"""Endpoints de orquestación n8n (entrega al orquestador).

POST finos que invocan EXACTAMENTE los mismos servicios que los comandos
CLI (vía única): el comando queda como vía de operación manual, el endpoint
como vía de disparo programado. Sin auth: red interna Docker, igual que el
resto de endpoints de operación. Cada respuesta es stats JSON puro que el
workflow consolida en Telegram.
"""

from __future__ import annotations

import logging

from ninja import Router
from ninja.errors import HttpError

from apps.core.services.alerts import send_telegram_alert
from apps.fundamentals.services.intrinsic import run_anchor_ingestion
from apps.supply_chain.services import discovery
from apps.supply_chain.services.inflections import run_prudence_monitor
from apps.tactics.services import blueprint as blueprint_svc

logger = logging.getLogger(__name__)

router = Router(tags=["orchestration"])


def _notify(text: str) -> None:
    """Digest Telegram best-effort: jamás tumba una corrida exitosa.

    El trabajo ya está hecho y persistido; el fallo de notificación se
    registra y sigue (review entrega orquestador).
    """
    try:
        send_telegram_alert(text)
    except Exception:  # pragma: no cover - send_telegram_alert no lanza hoy
        logger.exception("digest Telegram falló (trabajo preservado)")


def _fail(operation: str, exc: Exception) -> HttpError:
    """500 con rastro completo en logs: n8n solo ve el mensaje, nosotros el stack."""
    logger.exception("%s falló", operation)
    return HttpError(500, f"{operation} falló: {exc}")


@router.post("/fundamentals/ingest-anchors")
def ingest_anchors(request):
    """Anclas intrínsecas del universo vigilado (F59). Chain-start WF 11.

    Telegram solo si hay anclas nuevas (silencio doctrinal: sin novedad,
    sin mensaje — el dedup y la cadencia semanal evitan spam).
    """
    try:
        stats = run_anchor_ingestion(limit=25)
    except Exception as exc:
        raise _fail("ingesta de anclas", exc) from None
    if stats["computed"]:
        _notify(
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
        raise _fail("generación de blueprints", exc) from None
    if stats["generated"] or stats["stale"]:
        _notify(
            f"📐 TÁCTICA · {stats['generated']} blueprints generados, "
            f"{stats['aborted']} abortados (sin margen de seguridad), "
            f"{stats['stale']} obsoletos, {stats['skipped']} vigentes"
        )
    return stats


@router.post("/supply-chain/process-discovery")
def process_discovery(request):
    """Cola de descubrimiento con cap duro (F57-C). Drena solo: vía manual."""
    try:
        return discovery.process_discovery_queue(limit=discovery.DISCOVERY_RUN_CAP)
    except Exception as exc:
        raise _fail("procesado de discovery", exc) from None


@router.post("/supply-chain/discovery-cycle")
def discovery_cycle(request):
    """Ciclo maestro del descubrimiento (Fase W): EXPAND → FEED → SCAN → DRAIN.

    Un solo lock (single-flight): el 2º invocante espera y retorna stats
    limpios. El DRAIN ya notifica Telegram solo si evaluó; aquí no se repite.
    """
    try:
        return discovery.run_discovery_cycle()
    except Exception as exc:
        raise _fail("ciclo de discovery", exc) from None


@router.post("/supply-chain/prudence-monitor")
def prudence_monitor(request):
    """Monitor de prudencia: inflexiones + scorecard guard (F57-B)."""
    try:
        return run_prudence_monitor()
    except Exception as exc:
        raise _fail("monitor de prudencia", exc) from None
