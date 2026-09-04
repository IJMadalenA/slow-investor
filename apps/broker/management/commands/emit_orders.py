"""Emisión de pólizas al broker (Fase A.1, endurecida).

Traduce RESTING/GENERATED sin colocar a órdenes LIMIT en Alpaca paper.
Idempotencia total: client_order_id determinista (uuid5 de la póliza),
re-corridas sin efecto. La red vive FUERA de la transacción (la
re-entrega tras un crash es segura por dedup del broker) y cada póliza
está aislada: un fallo jamás aborta la corrida de las demás.
"""

from __future__ import annotations

from alpaca.common.exceptions import APIError
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone as dj_timezone

from apps.broker.alpaca_service import AlpacaService, client_order_id, status_str
from apps.core.models import SystemEvent
from apps.tactics.models import TradeBlueprint

# Solo rechazos de VALIDACIÓN son terminales. 429/5xx/transporte son
# transitorios: evento ERROR y el próximo cron reintenta (idempotente).
REJECT_TERMINAL_STATUS = {400, 404, 422}


class Command(BaseCommand):
    help = "Emite al broker (Alpaca paper) las pólizas RESTING/GENERATED sin colocar."

    def _record_rejection(self, locked: TradeBlueprint, status_code: int, exc: Exception) -> None:
        ticker = locked.outcome.verdict.company.ticker
        locked.order_status = TradeBlueprint.OrderStatus.REJECTED
        locked.broker_status = f"rejected:{status_code}"
        locked.last_synced_at = dj_timezone.now()
        locked.save(update_fields=["order_status", "broker_status", "last_synced_at", "updated_at"])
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

    def _isolation_error(self, blueprint: TradeBlueprint, step: str, exc: Exception) -> None:
        company = blueprint.outcome.verdict.company
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.ERROR,
            company=company,
            message=f"{company.ticker}: emit falló en {step} — {exc}",
            payload={
                "ticker": company.ticker,
                "blueprint": str(blueprint.pk),
                "step": step,
                "detail": str(exc)[:500],
            },
        )

    def handle(self, *args: str, **options: str) -> None:
        service = AlpacaService()
        stats = {"emitted": 0, "rejected": 0, "skipped": 0, "errors": 0}

        candidates = (
            TradeBlueprint.objects.filter(
                status__in=[TradeBlueprint.Status.RESTING, TradeBlueprint.Status.GENERATED],
                order_status__isnull=True,
                broker_order_id__isnull=True,
            )
            .select_related("outcome__verdict__company")
            .order_by("created_at")
        )

        # --- fase 1: red sin locks — re-emisión segura por client_order_id ---
        placed: list[tuple[TradeBlueprint, object]] = []
        rejected: list[tuple[TradeBlueprint, int, APIError]] = []
        for blueprint in candidates:
            ticker = blueprint.outcome.verdict.company.ticker
            try:
                order = service.submit_order(blueprint)
            except APIError as exc:
                status_code = getattr(exc, "status_code", None) or 500
                if status_code in REJECT_TERMINAL_STATUS:
                    rejected.append((blueprint, status_code, exc))
                else:
                    stats["errors"] += 1
                    self._isolation_error(blueprint, "submit_order", exc)
                continue
            except Exception as exc:  # noqa: BLE001 — aislamiento por diseño
                stats["errors"] += 1
                self._isolation_error(blueprint, "submit_order", exc)
                continue
            placed.append((blueprint, order))

        # --- fase 2: transacciones cortas de solo-escritura ---
        for blueprint, order in placed:
            try:
                with transaction.atomic():
                    locked = TradeBlueprint.objects.select_for_update().get(pk=blueprint.pk)
                    if locked.order_status is not None or locked.broker_order_id is not None:
                        stats["skipped"] += 1  # carrera: otro proceso ya la colocó
                        continue
                    ticker = locked.outcome.verdict.company.ticker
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
            except Exception as exc:  # noqa: BLE001 — aislamiento por diseño
                stats["errors"] += 1
                self._isolation_error(blueprint, "persist", exc)

        for blueprint, status_code, exc in rejected:
            try:
                with transaction.atomic():
                    locked = TradeBlueprint.objects.select_for_update().get(pk=blueprint.pk)
                    if locked.order_status is not None:
                        stats["skipped"] += 1
                        continue
                    self._record_rejection(locked, status_code, exc)
                    stats["rejected"] += 1
            except Exception as exc:  # noqa: BLE001 — aislamiento por diseño
                stats["errors"] += 1
                self._isolation_error(blueprint, "reject", exc)

        self.stdout.write(
            f"emit_orders: {stats['emitted']} emitidas, {stats['rejected']} rechazadas, "
            f"{stats['skipped']} omitidas, {stats['errors']} errores aislados"
        )
