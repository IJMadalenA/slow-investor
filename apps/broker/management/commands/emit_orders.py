"""Emisión de pólizas al broker (Fase A.1, endurecida).

Traduce RESTING/GENERATED sin colocar a órdenes LIMIT en Alpaca paper.
Idempotencia total: client_order_id determinista (uuid5 de la póliza),
re-corridas sin efecto. La red vive FUERA de la transacción (la
re-entrega tras un crash es segura por dedup del broker) y cada póliza
está aislada: un fallo jamás aborta la corrida de las demás.
"""

from __future__ import annotations

from decimal import Decimal

from alpaca.common.exceptions import APIError
from alpaca.trading.models import Order
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone as dj_timezone

from apps.broker import events
from apps.broker.alpaca_service import AlpacaService, client_order_id, status_str
from apps.core.models import SystemEvent
from apps.market.services.prices import latest_price
from apps.supply_chain.models import VerdictOutcome
from apps.tactics.models import TradeBlueprint

# Aristocracia de sacrificio (B.3): peor nivel primero; tesis muerta antes
# que nivel; mayor distancia precio↔LIMIT antes que trampa cercana.
LEVEL_SACRIFICE_RANK = {"STRONG_BUY": 3, "BUY": 2, "SPECULATIVE_BUY": 1}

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

    def _sacrifice_rank(self, blueprint: TradeBlueprint) -> tuple:
        """Ordo amoris del sacrificio: 0º tesis muerta (la verdad manda sobre
        el nivel), 1º peor veredicto, 2º MAYOR distancia precio↔LIMIT (la
        trampa lejana duele menos), tie-break determinista."""
        company = blueprint.outcome.verdict.company
        close = latest_price(company.ticker)
        distance = None
        if close is not None and close.close and close.close > 0:
            distance = (Decimal(str(close.close)) - blueprint.limit_price) / Decimal(
                str(close.close)
            )
        # Orden ascendente: la tesis MUERTA (0) muere antes que la viva (1) —
        # la verdad presente aplasta al nivel (decreto del operador).
        thesis_dead = (
            0 if blueprint.outcome.thesis_state != VerdictOutcome.ThesisState.VIGENTE else 1
        )
        return (
            thesis_dead,
            LEVEL_SACRIFICE_RANK.get(blueprint.outcome.verdict.verdict, 9),
            -(distance if distance is not None else Decimal("0")),
            blueprint.pk,
        )

    def _sacrifice(
        self, service: AlpacaService, deficit: Decimal, stats: dict
    ) -> tuple[Decimal, list[str]]:
        """Mata el mínimo de trampas RESTING vivas necesario para liberar
        `deficit` de buying power. Devuelve (liberado, tickers sacrificados).
        Red fuera de locks: cancel → transacción corta de re-marca."""
        pool = list(
            TradeBlueprint.objects.filter(
                status=TradeBlueprint.Status.RESTING,
                broker_order_id__isnull=False,
            )
            .exclude(
                order_status__in=[
                    TradeBlueprint.OrderStatus.CANCELLED,
                    TradeBlueprint.OrderStatus.REJECTED,
                ]
            )
            .select_related("outcome__verdict__company")
        )
        pool.sort(key=self._sacrifice_rank)
        freed = Decimal("0")
        killed: list[str] = []
        for victim in pool:
            if freed >= deficit:
                break  # sacrificio MÍNIMO: jamás más de lo necesario
            try:
                service.cancel_order(victim.broker_order_id)
            except Exception as exc:  # la red sangra: dejar de matar, fail-safe
                stats["errors"] += 1
                self._isolation_error(victim, "cannibalize", exc)
                break
            try:
                # Clasificación post-cancel (L3-1): la verdad material manda.
                # Un 422 "already filled" jamás llega aquí (el adapter lo
                # re-lanza y el abort previo deja la víctima intacta al Vigía).
                order = service.get_order(victim.broker_order_id)
                filled_qty = Decimal(str(order.filled_qty or 0))
                filled_avg = (
                    Decimal(str(order.filled_avg_price))
                    if order.filled_avg_price is not None
                    else None
                )
            except Exception as exc:
                # sin clasificación no se re-marca a ciegas: la póliza queda
                # viva y el próximo ciclo reintenta (cancel 404-tolerante)
                stats["errors"] += 1
                self._isolation_error(victim, "cannibalize_classify", exc)
                break
            try:
                with transaction.atomic():
                    locked = TradeBlueprint.objects.select_for_update().get(pk=victim.pk)
                    if locked.status != TradeBlueprint.Status.RESTING or locked.order_status in (
                        TradeBlueprint.OrderStatus.CANCELLED,
                        TradeBlueprint.OrderStatus.REJECTED,
                    ):
                        continue  # carrera: otra corrida ya la mató
                    ticker = locked.outcome.verdict.company.ticker
                    if filled_qty > 0:
                        # L3-1: fill parcial = acciones REALES — FILLED jamás
                        # CANCELLED; el Vigía las escuda (OCO + lote) en el
                        # ciclo siguiente.
                        locked.order_status = TradeBlueprint.OrderStatus.FILLED
                        locked.broker_filled_qty = filled_qty
                        locked.broker_filled_avg_price = filled_avg
                        locked.broker_status = status_str(order.status)
                        freed_note = f"fill parcial preservado ({filled_qty} acciones reales)"
                    else:
                        locked.order_status = TradeBlueprint.OrderStatus.CANCELLED
                        locked.broker_status = "cancelled:cannibalized"
                        freed_note = f"liberado ${locked.position_value}"
                    locked.last_synced_at = dj_timezone.now()
                    locked.save(
                        update_fields=[
                            "order_status",
                            "broker_status",
                            "last_synced_at",
                            "updated_at",
                        ]
                        + (
                            ["broker_filled_qty", "broker_filled_avg_price"]
                            if filled_qty > 0
                            else []
                        )
                    )
                    events.record_event(
                        kind=SystemEvent.Kind.TACTICS,
                        company=locked.outcome.verdict.company,
                        message=(
                            f"{ticker}: póliza RESTING SACRIFICADA para financiar "
                            f"GENERATED inminente — {freed_note} "
                            "(canibalismo táctico B.3)"
                        ),
                        payload={
                            "ticker": ticker,
                            "blueprint": str(locked.pk),
                            "broker_order_id": str(locked.broker_order_id),
                        },
                        dedup_key=f"CANNIBAL:{locked.broker_order_id}",
                    )
                    if filled_qty > 0:
                        # el ledger solo libera lo NO llenado: lo llenado ya
                        # consumió dinero real (L3-1, aritmética conservadora)
                        freed += (Decimal(str(locked.shares)) - filled_qty) * locked.limit_price
                    else:
                        freed += locked.position_value
                    killed.append(ticker)
                    stats["cannibalized"] += 1
            except Exception as exc:  # aislamiento por diseño
                stats["errors"] += 1
                self._isolation_error(victim, "cannibalize_mark", exc)
                break
        return freed, killed

    def _sacrifice_lost(self, blueprint: TradeBlueprint, killed: list[str], exc: Exception) -> None:
        """Decreto diferido puro: las víctimas sacrificadas quedan muertas
        (CANCELLED terminal, jamás resurrección :can2). La pérdida se delata
        inmutable; la liquidez liberada persiste para el próximo ciclo."""
        ticker = blueprint.outcome.verdict.company.ticker
        wrapped = RuntimeError(
            f"{exc} | víctimas quedan muertas por decreto "
            f"({', '.join(killed)}) — la liquidez liberada persiste para el "
            "siguiente ciclo (diferido puro)"
        )
        events.record_error(
            company=blueprint.outcome.verdict.company,
            ticker=ticker,
            blueprint_id=blueprint.pk,
            step="submit_tras_sacrificio",
            exc=wrapped,
        )

    def handle(self, *args: str, **options: str) -> None:
        if settings.TACTICAL_BUY_PAUSED:
            self.stdout.write("compras congeladas: emit_orders no emite")
            return
        service = AlpacaService()
        stats = {
            "emitted": 0,
            "rejected": 0,
            "skipped": 0,
            "errors": 0,
            "cannibalized": 0,
            "scarcity": 0,
        }

        candidates = (
            TradeBlueprint.objects.filter(
                status__in=[TradeBlueprint.Status.RESTING, TradeBlueprint.Status.GENERATED],
                order_status__isnull=True,
                broker_order_id__isnull=True,
            )
            .select_related("outcome__verdict__company")
            .order_by("created_at")
        )
        # Aristocracia de emisión: GENERATED primero (prioridad máxima) y
        # mejor nivel de veredicto primero dentro de cada clase.
        generated = sorted(
            (bp for bp in candidates if bp.status == TradeBlueprint.Status.GENERATED),
            key=lambda bp: (-LEVEL_SACRIFICE_RANK.get(bp.outcome.verdict.verdict, 0), bp.pk),
        )
        resting = [bp for bp in candidates if bp.status == TradeBlueprint.Status.RESTING]

        # Ledger de liquidez local (§3 RFC): UNA sola lectura real del Tesoro;
        # cancels suman localmente, submits restan localmente — cero re-polls.
        account = service.get_account()
        liquidity = account["buying_power"]

        # --- fase 1: red sin locks — re-emisión segura por client_order_id ---
        placed: list[tuple[TradeBlueprint, Order]] = []
        rejected: list[tuple[TradeBlueprint, int, APIError]] = []
        for blueprint in [*generated, *resting]:
            ticker = blueprint.outcome.verdict.company.ticker
            need = blueprint.position_value or Decimal("0")
            killed: list[str] = []
            if need > liquidity:
                deficit = need - liquidity
                freed, killed = self._sacrifice(service, deficit, stats)
                liquidity += freed
                if freed < deficit:
                    # Escasez estructural: muertas todas las trampas y aún no
                    # cubre — la póliza queda GENERATED y reintenta el próximo
                    # ciclo (diferido puro por decreto; jamás resurrección).
                    stats["scarcity"] += 1
                    events.record_event(
                        kind=SystemEvent.Kind.ERROR,
                        company=blueprint.outcome.verdict.company,
                        message=(
                            f"{ticker}: ESCASEZ estructural de buying power — "
                            f"sacrificadas {len(killed)} trampas ({freed}) y sigue "
                            f"faltando {deficit - freed}; emisión diferida al "
                            "próximo ciclo (decreto: sin resurrección)"
                        ),
                        payload={"ticker": ticker, "blueprint": str(blueprint.pk)},
                        dedup_key=f"CARTERA:escasez:{dj_timezone.localdate()}",
                    )
                    continue
            try:
                order = service.submit_order(blueprint)
            except APIError as exc:
                status_code = getattr(exc, "status_code", None) or 500
                if status_code in REJECT_TERMINAL_STATUS:
                    rejected.append((blueprint, status_code, exc))
                else:
                    stats["errors"] += 1
                    self._isolation_error(blueprint, "submit_order", exc)
                if killed:
                    self._sacrifice_lost(blueprint, killed, exc)
                continue
            except Exception as exc:  # aislamiento por diseño
                stats["errors"] += 1
                self._isolation_error(blueprint, "submit_order", exc)
                if killed:
                    self._sacrifice_lost(blueprint, killed, exc)
                continue
            placed.append((blueprint, order))
            liquidity -= need  # ledger local: la reserva la descuenta el run

        # --- fase 2: transacciones cortas de solo-escritura ---
        for blueprint, order in placed:
            try:
                with transaction.atomic():
                    try:
                        locked = TradeBlueprint.objects.select_for_update().get(pk=blueprint.pk)
                    except TradeBlueprint.DoesNotExist:
                        # Rollback distribuido (B2): el engine borró la póliza
                        # mientras la orden volaba al broker. La orden no puede
                        # quedar viva sin dueño (llenaría sin OCO ni registro)
                        # — se cancela y queda en el ledger.
                        service.cancel_order(order.id)
                        events.record_event(
                            kind=SystemEvent.Kind.ERROR,
                            company=None,
                            message=(
                                f"orden huérfana cancelada ({order.id}) — la póliza "
                                "desapareció tras el submit (rollback distribuido)"
                            ),
                            payload={
                                "blueprint": str(blueprint.pk),
                                "broker_order_id": str(order.id),
                            },
                            dedup_key=f"BROKER:orphan:{order.id}",
                        )
                        stats["errors"] += 1
                        continue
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
            except Exception as exc:  # aislamiento por diseño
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
            except Exception as exc:  # aislamiento por diseño
                stats["errors"] += 1
                self._isolation_error(blueprint, "reject", exc)

        self.stats = stats  # el endpoint /broker/emit lo lee tras handle() (un retorno
        # escrito por Django execute() rompería el CLI con un dict en stdout)
        self.stdout.write(
            f"emit_orders: {stats['emitted']} emitidas, {stats['rejected']} rechazadas, "
            f"{stats['skipped']} omitidas, {stats['errors']} errores aislados"
        )
