"""Circuito de vuelta: polling del broker (Fase A.1).

Reconcilia el estado de las órdenes colocadas, registra fills con
idempotencia por activity id (BrokerFillEvent) y emite la protección OCO
GTC una sola vez tras el primer fill. Frecuencia doctrinal: cada 15 min.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone as dj_timezone

from apps.broker.alpaca_service import (
    AlpacaService,
    activity_fields,
    map_broker_status,
    status_str,
)
from apps.broker.models import BrokerFillEvent
from apps.core.models import SystemEvent
from apps.tactics.models import TradeBlueprint


class Command(BaseCommand):
    help = "Sincroniza órdenes y fills del broker con las pólizas (idempotente)."

    def handle(self, *args: str, **options: str) -> None:
        service = AlpacaService()
        stats = {"synced": 0, "filled": 0, "closed": 0, "oco": 0, "fills": 0}

        open_blueprints = (
            TradeBlueprint.objects.filter(broker_order_id__isnull=False)
            .exclude(
                order_status__in=[
                    TradeBlueprint.OrderStatus.CANCELLED,
                    TradeBlueprint.OrderStatus.REJECTED,
                ]
            )
            .select_related("outcome__verdict__company")
        )
        order_ids = {bp.broker_order_id for bp in open_blueprints}
        activities_by_order: dict[uuid.UUID, list[dict]] = {}
        if order_ids:
            # Se traen todos los fills (la cuenta es dedicada) y se filtra
            # client-side: la query con ~100 order_ids 422ea en Alpaca.
            for activity in service.get_trade_activities():
                activity_order = uuid.UUID(str(activity["order_id"]))
                if activity_order in order_ids:
                    activities_by_order.setdefault(activity_order, []).append(activity)

        for blueprint in open_blueprints:
            ticker = blueprint.outcome.verdict.company.ticker
            broker_order = service.get_order(blueprint.broker_order_id)
            broker_status = status_str(broker_order.status)
            mapped = map_broker_status(broker_status)
            with transaction.atomic():
                locked = TradeBlueprint.objects.select_for_update().get(pk=blueprint.pk)
                locked.broker_status = broker_status
                locked.broker_filled_qty = Decimal(str(broker_order.filled_qty or 0))
                locked.broker_filled_avg_price = (
                    Decimal(str(broker_order.filled_avg_price))
                    if broker_order.filled_avg_price is not None
                    else None
                )
                locked.last_synced_at = dj_timezone.now()

                if locked.order_status is None:
                    # Emit crasheado post-submit: la orden existe en el broker,
                    # la póliza aún no sabe de ella. Normalizar por la máquina
                    # (None→PLACED) antes de cualquier transición posterior.
                    locked.order_status = TradeBlueprint.OrderStatus.PLACED

                if mapped == "FILLED" and locked.order_status != "FILLED":
                    locked.order_status = TradeBlueprint.OrderStatus.FILLED
                    stats["filled"] += 1
                elif mapped in ("CANCELLED", "REJECTED") and locked.order_status not in (
                    "CANCELLED",
                    "REJECTED",
                ):
                    locked.order_status = mapped
                    SystemEvent.objects.create(
                        kind=SystemEvent.Kind.TACTICS,
                        company=locked.outcome.verdict.company,
                        message=f"{ticker}: la orden terminó en {mapped} ({broker_status})",
                        payload={
                            "ticker": ticker,
                            "blueprint": str(locked.pk),
                            "broker_status": broker_status,
                        },
                    )
                    stats["closed"] += 1
                else:
                    stats["synced"] += 1

                locked.save()

                for activity in activities_by_order.get(locked.broker_order_id, []):
                    _, created = BrokerFillEvent.objects.get_or_create(
                        alpaca_activity_id=str(activity["id"]),
                        defaults={
                            "blueprint": locked,
                            **activity_fields(activity),
                        },
                    )
                    if created:
                        stats["fills"] += 1
                        SystemEvent.objects.create(
                            kind=SystemEvent.Kind.TACTICS,
                            company=locked.outcome.verdict.company,
                            message=(
                                f"{ticker}: FILL {activity['qty']}@{activity['price']} "
                                f"(cum {activity['cum_qty']}) — póliza viviendo en el mercado"
                            ),
                            payload={
                                "ticker": ticker,
                                "blueprint": str(locked.pk),
                                "activity_id": str(activity["id"]),
                            },
                        )

                # Protección post-fill: OCO GTC una sola vez (guard + uuid5:oco).
                if (
                    locked.order_status == TradeBlueprint.OrderStatus.FILLED
                    and locked.broker_oco_order_id is None
                    and locked.broker_filled_qty
                    and locked.broker_filled_qty >= 1
                ):
                    oco = service.submit_oco(locked, qty=int(locked.broker_filled_qty))
                    locked.broker_oco_order_id = oco.id
                    locked.save(update_fields=["broker_oco_order_id", "updated_at"])
                    SystemEvent.objects.create(
                        kind=SystemEvent.Kind.TACTICS,
                        company=locked.outcome.verdict.company,
                        message=(
                            f"{ticker}: protección OCO GTC emitida "
                            f"(TP {locked.tp_price} / SL {locked.sl_price}) → {oco.id}"
                        ),
                        payload={
                            "ticker": ticker,
                            "blueprint": str(locked.pk),
                            "oco_order_id": str(oco.id),
                        },
                    )
                    stats["oco"] += 1

        self.stdout.write(
            f"sync_alpaca: {stats['synced']} sync, {stats['filled']} llenadas, "
            f"{stats['closed']} cerradas, {stats['oco']} OCO, {stats['fills']} fills nuevos"
        )
