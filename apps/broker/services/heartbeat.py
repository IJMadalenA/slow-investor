"""El Centinela (B.1): latido diario de infraestructura.

Lectura pura — cero escrituras en DB (el historial de ejecuciones de n8n es
su registro de auditoría). Audita: DB íntegra, pólizas vivas, fills del día,
OCOs armados y el Tesoro Real de Alpaca. Un 🟢 diario en Telegram prueba la
vida del servidor; el silencio (o el crash → errorWorkflow) delata la muerte.
"""

from __future__ import annotations

import logging
from typing import Any

from django.db.models import Count, Q
from django.utils import timezone as dj_timezone

from apps.broker.alpaca_service import AlpacaService
from apps.broker.models import BrokerFillEvent
from apps.tactics.models import TradeBlueprint

logger = logging.getLogger(__name__)


def run_heartbeat(service: AlpacaService | None = None) -> dict[str, Any]:
    """Audita los procesos vitales y grita 🟢 (o muere en voz alta).

    La caída de Alpaca propaga la excepción: el endpoint responde 500 y el
    errorWorkflow de n8n envía su propia alerta — doble cobertura del
    silencio: mensaje ausente O crash alertado = servidor muerto.
    """
    svc = service or AlpacaService()
    owns = service is None  # L2-A1: solo cierra quien crea
    try:
        return _probe(svc)
    finally:
        if owns:
            svc.close()


def _probe(svc: AlpacaService) -> dict[str, Any]:
    """Lectura pura: un statement de agregación condicional para los 3
    conteos de póliza (snapshot internamente consistente — el skew entre
    statements que un fill en vuelo podría causar queda eliminado)."""
    account = svc.get_account()

    today = dj_timezone.localdate()
    counts = TradeBlueprint.objects.filter(broker_order_id__isnull=False).aggregate(
        live=Count(
            "id",
            filter=~Q(
                order_status__in=[
                    TradeBlueprint.OrderStatus.CANCELLED,
                    TradeBlueprint.OrderStatus.REJECTED,
                ]
            ),
        ),
        filled_open=Count(
            "id",
            filter=Q(
                order_status=TradeBlueprint.OrderStatus.FILLED,
                oco_resolved_at__isnull=True,
            ),
        ),
        ocos_alive=Count(
            "id",
            filter=Q(broker_oco_order_id__isnull=False, oco_resolved_at__isnull=True),
        ),
    )
    live_policies = counts["live"]
    filled_open = counts["filled_open"]
    ocos_alive = counts["ocos_alive"]
    fills_today = BrokerFillEvent.objects.filter(created_at__date=today).count()

    stats: dict[str, Any] = {
        "db_ok": True,
        "live_policies": live_policies,
        "filled_open": filled_open,
        "ocos_alive": ocos_alive,
        "fills_today": fills_today,
        **account,
    }

    # import tardío: los tests parchean la frontera (alerts) y el autouse del
    # conftest cubre así TODAS las llamadas del centinela.
    from apps.core.services.alerts import send_telegram_alert

    try:
        send_telegram_alert(
            f"🟢 SISTEMA OPERATIVO · {live_policies} pólizas vivas · "
            f"{ocos_alive} OCO armados · {fills_today} fills hoy · "
            f"EQUITY ${account['equity']:,.0f} · BP ${account['buying_power']:,.0f}"
        )
    except Exception:  # best-effort: la lectura ya está hecha y en respuesta
        logger.exception("telegram del latido falló (lectura preservada)")

    return stats
