"""Emisión de pólizas al broker (Fase A.1).

Traduce RESTING/GENERATED sin colocar a órdenes LIMIT en Alpaca paper.
Idempotencia total: client_order_id determinista (uuid5 de la póliza),
re-corridas sin efecto, carrera protegida con select_for_update.
"""

from __future__ import annotations

from alpaca.common.exceptions import APIError
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone as dj_timezone

from apps.broker.alpaca_service import AlpacaService, client_order_id, status_str
from apps.core.models import SystemEvent
from apps.tactics.models import TradeBlueprint


class Command(BaseCommand):
    help = "Emite al broker (Alpaca paper) las pólizas RESTING/GENERATED sin colocar."

    def handle(self, *args: str, **options: str) -> None:
        service = AlpacaService()
        stats = {"emitted": 0, "rejected": 0, "skipped": 0}

        candidates = (
            TradeBlueprint.objects.filter(
                status__in=[TradeBlueprint.Status.RESTING, TradeBlueprint.Status.GENERATED],
                order_status__isnull=True,
                broker_order_id__isnull=True,
            )
            .select_related("outcome__verdict__company")
            .order_by("created_at")
        )
        for blueprint in candidates:
            ticker = blueprint.outcome.verdict.company.ticker
            with transaction.atomic():
                locked = TradeBlueprint.objects.select_for_update().get(pk=blueprint.pk)
                if locked.order_status is not None or locked.broker_order_id is not None:
                    # Carrera con otra corrida o con el sync: nadie duplica.
                    stats["skipped"] += 1
                    continue
                try:
                    order = service.submit_order(locked)
                except APIError as exc:
                    status_code = getattr(exc, "status_code", None) or 500
                    if 400 <= status_code < 500:
                        locked.order_status = TradeBlueprint.OrderStatus.REJECTED
                        locked.broker_status = f"rejected:{status_code}"
                        locked.last_synced_at = dj_timezone.now()
                        locked.save(
                            update_fields=[
                                "order_status",
                                "broker_status",
                                "last_synced_at",
                                "updated_at",
                            ]
                        )
                        SystemEvent.objects.create(
                            kind=SystemEvent.Kind.TACTICS,
                            company=locked.outcome.verdict.company,
                            message=f"{ticker}: orden RECHAZADA por el broker (HTTP {status_code})",
                            payload={
                                "ticker": ticker,
                                "blueprint": str(locked.pk),
                                "status": status_code,
                                "detail": str(exc)[:500],
                            },
                        )
                        stats["rejected"] += 1
                        continue
                    raise  # transport/server error: re-corrida idempotente lo recupera

                locked.broker_order_id = order.id
                locked.client_order_id = client_order_id(locked.pk)
                locked.broker_status = status_str(order.status)
                locked.submitted_at = order.submitted_at or dj_timezone.now()
                locked.last_synced_at = dj_timezone.now()
                locked.order_status = TradeBlueprint.OrderStatus.PLACED
                locked.save(
                    update_fields=[
                        "broker_order_id",
                        "client_order_id",
                        "broker_status",
                        "submitted_at",
                        "last_synced_at",
                        "order_status",
                        "updated_at",
                    ]
                )
                SystemEvent.objects.create(
                    kind=SystemEvent.Kind.TACTICS,
                    company=locked.outcome.verdict.company,
                    message=(
                        f"{ticker}: orden LIMIT enviada al broker ({locked.entry_tif}, "
                        f"{locked.shares}x{locked.limit_price}) → PLACED"
                    ),
                    payload={
                        "ticker": ticker,
                        "blueprint": str(locked.pk),
                        "broker_order_id": str(order.id),
                        "client_order_id": str(locked.client_order_id),
                        "entry_tif": locked.entry_tif,
                    },
                )
                stats["emitted"] += 1

        self.stdout.write(
            f"emit_orders: {stats['emitted']} emitidas, "
            f"{stats['rejected']} rechazadas, {stats['skipped']} omitidas"
        )
