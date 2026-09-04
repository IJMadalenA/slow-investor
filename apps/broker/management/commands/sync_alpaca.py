"""Circuito de vuelta: polling del broker (Fase A.1, endurecido).

Reconcilia el estado de las órdenes colocadas, registra fills con
idempotencia por activity id (BrokerFillEvent) y emite la protección OCO
GTC una sola vez tras el primer fill. Frecuencia doctrinal: cada 15 min.

Robustez (auditoría): la red vive FUERA de las transacciones (los locks de
fila compiten con el heat del engine) y cada póliza está aislada — una
excepción de una orden jamás aborta la corrida de las demás.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

from alpaca.trading.models import Order
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone as dj_timezone

from apps.broker import events
from apps.broker.alpaca_service import (
    OPEN_BROKER_STATUSES,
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

    def _isolation_error(self, blueprint: TradeBlueprint, step: str, exc: Exception) -> bool:
        """Fallo de una póliza aislado: evento ERROR con dedup (mismo
        póliza+step+error = un solo evento en el ledger). La póliza no cambia
        de estado — el próximo sync reintenta. True si el evento es nuevo."""
        return events.record_error(
            company=blueprint.outcome.verdict.company,
            ticker=blueprint.outcome.verdict.company.ticker,
            blueprint_id=blueprint.pk,
            step=step,
            exc=exc,
        )

    def handle(self, *args: str, **options: str) -> None:
        service = AlpacaService()
        stats = {
            "synced": 0,
            "filled": 0,
            "closed": 0,
            "oco": 0,
            "fills": 0,
            "errors": 0,
            "unknown": 0,
        }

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

        # --- fase 1: red sin locks (batch + aislada por póliza) ---
        batch_ok = False
        broker_state: dict[uuid.UUID, Order] = {}
        try:
            # Batch (paginado) de todas las órdenes de la cuenta; el sync solo
            # necesita las nuestras.
            for order in service.get_orders_all():
                broker_state[order.id] = order
            batch_ok = True
        except Exception as exc:  # aislamiento por diseño
            # UN evento agregado: 106 eventos idénticos por corrida es tormenta
            events.record_error(
                company=None, ticker="batch", blueprint_id=None, step="get_orders_all", exc=exc
            )
            stats["errors"] += 1

        activities_by_order: dict[uuid.UUID, list[dict]] = {}
        try:
            # Se traen todos los fills (la cuenta es dedicada) y se filtra
            # client-side: la query con ~100 order_ids 422ea en Alpaca.
            after = dj_timezone.now() - timedelta(days=30)
            for activity in service.get_trade_activities(after=after):
                activity_order = uuid.UUID(str(activity["order_id"]))
                if activity_order in broker_state:
                    activities_by_order.setdefault(activity_order, []).append(activity)
        except Exception as exc:  # aislamiento por diseño
            stats["errors"] += 1
            self.stdout.write(f"activities falló: {exc}")

        # --- fase 1.5: red de órdenes desconocidas (consecuencia de la ley
        # B8: toda orden de la cuenta pertenece al sistema — una abierta sin
        # blueprint es huérfana). Solo delata, jamás cancela: la carrera
        # emit→save haría que una orden en vuelo parezca desconocida.
        if batch_ok:
            known_ids = set(
                TradeBlueprint.objects.exclude(broker_order_id=None).values_list(
                    "broker_order_id", flat=True
                )
            )
            for order_id, order in broker_state.items():
                if order_id in known_ids:
                    continue
                if status_str(order.status) not in OPEN_BROKER_STATUSES:
                    continue  # terminal: el broker ya la archivó, no es riesgo
                events.record_event(
                    kind=SystemEvent.Kind.ERROR,
                    company=None,
                    message=(
                        f"ORDEN DESCONOCIDA en la cuenta: {order_id} "
                        f"({order.symbol}, {status_str(order.status)}) — huérfana "
                        "sin blueprint. Requiere decisión del operador."
                    ),
                    payload={
                        "broker_order_id": str(order_id),
                        "symbol": order.symbol,
                        "broker_status": status_str(order.status),
                    },
                    dedup_key=f"BROKER:unknown:{order_id}",
                )
                stats["unknown"] += 1

        # --- fase 2: transacciones cortas de solo-escritura ---
        oco_pending: list[TradeBlueprint] = []
        for blueprint in open_blueprints:
            broker_order = broker_state.get(blueprint.broker_order_id)
            if broker_order is None:
                if batch_ok:
                    # El batch OK pero la orden no está: Alpaca purga el
                    # historial (~90 días) — visible en el ledger, sin cambio
                    # de estado (el próximo sync reintenta).
                    events.record_error(
                        company=blueprint.outcome.verdict.company,
                        ticker=blueprint.outcome.verdict.company.ticker,
                        blueprint_id=blueprint.pk,
                        step="orden_ausente_del_broker",
                        exc=RuntimeError(
                            f"la orden {blueprint.broker_order_id} ya no existe en el broker"
                        ),
                    )
                    stats["errors"] += 1
                continue
            try:
                with transaction.atomic():
                    ticker = blueprint.outcome.verdict.company.ticker
                    locked = TradeBlueprint.objects.select_for_update().get(pk=blueprint.pk)
                    if locked.order_status in (
                        TradeBlueprint.OrderStatus.CANCELLED,
                        TradeBlueprint.OrderStatus.REJECTED,
                    ):
                        continue  # murió bajo nuestras espaldas: nada que hacer
                    locked.broker_status = status_str(broker_order.status)
                    locked.broker_filled_qty = Decimal(str(broker_order.filled_qty or 0))
                    locked.broker_filled_avg_price = (
                        Decimal(str(broker_order.filled_avg_price))
                        if broker_order.filled_avg_price is not None
                        else None
                    )
                    locked.last_synced_at = dj_timezone.now()

                    if locked.order_status is None:
                        # Emit crasheado post-submit: la orden existe en el
                        # broker, la póliza aún no sabe de ella. Normalizar
                        # por la máquina (None→PLACED) antes de transicionar.
                        locked.order_status = TradeBlueprint.OrderStatus.PLACED

                    mapped = map_broker_status(locked.broker_status)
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
                            message=f"{ticker}: la orden terminó en {mapped}",
                            payload={
                                "ticker": ticker,
                                "blueprint": str(locked.pk),
                                "broker_status": locked.broker_status,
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

                    # Protección post-fill pendiente: se emite FUERA de la
                    # transacción (fase 3) — el dedup por client_order_id:oco
                    # hace segura la re-entrega si el proceso muere a mitad.
                    if (
                        locked.order_status == TradeBlueprint.OrderStatus.FILLED
                        and locked.broker_oco_order_id is None
                        and locked.broker_filled_qty
                        and locked.broker_filled_qty >= 1
                    ):
                        oco_pending.append(locked)
            except Exception as exc:  # aislamiento por diseño
                stats["errors"] += 1
                self._isolation_error(blueprint, "reconcile", exc)

        # --- fase 3: OCO fuera de locks (idempotente por client_order_id) ---
        for blueprint in oco_pending:
            ticker = blueprint.outcome.verdict.company.ticker
            try:
                # Decimal directo: truncar un fill fraccional vendería de menos
                oco = service.submit_oco(blueprint, qty=blueprint.broker_filled_qty)
                with transaction.atomic():
                    locked = TradeBlueprint.objects.select_for_update().get(pk=blueprint.pk)
                    if locked.broker_oco_order_id is None:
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
            except Exception as exc:  # aislamiento por diseño
                stats["errors"] += 1
                self._isolation_error(blueprint, "submit_oco", exc)

        self.stdout.write(
            f"sync_alpaca: {stats['synced']} sync, {stats['filled']} llenadas, "
            f"{stats['closed']} cerradas, {stats['oco']} OCO, {stats['fills']} fills "
            f"nuevos, {stats['errors']} errores aislados, {stats['unknown']} desconocidas"
        )
