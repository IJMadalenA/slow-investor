"""El Vigía (Fase A.2): reconciliación de órdenes, fills y ciclo OCO.

Única implementación del circuito de vuelta — `sync_alpaca` (CLI) y el
endpoint `/api/v1/broker/sync` (n8n) llaman a `run_sync()`: cero
discrepancias de comportamiento por origen de ejecución (Q2).

Robustez: la red vive FUERA de las transacciones (los locks de fila
compiten con el heat del engine) y cada póliza está aislada — una
excepción de una orden jamás aborta la corrida de las demás.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from decimal import Decimal

from alpaca.trading.models import Order
from django.db import transaction
from django.utils import timezone as dj_timezone

from apps.broker import events
from apps.broker.alpaca_service import (
    OPEN_BROKER_STATUSES,
    AlpacaService,
    BrokerProtocolError,
    activity_fields,
    map_broker_status,
    status_str,
)
from apps.broker.models import BrokerFillEvent
from apps.core.models import SystemEvent
from apps.portfolio.models import Position
from apps.tactics.models import TradeBlueprint

logger = logging.getLogger(__name__)

ACTIVITIES_WINDOW_DAYS = 30
ORPHAN_PURGE_GRACE_MINUTES = 10  # ventana de vuelo de emit: segundos (L5-1)


def _record_missing_order(blueprint: TradeBlueprint) -> bool:
    """El batch OK pero la orden no está: Alpaca purga el historial (~90
    días) — visible en el ledger, sin cambio de estado. True si es nuevo."""
    return events.record_error(
        company=blueprint.outcome.verdict.company,
        ticker=blueprint.outcome.verdict.company.ticker,
        blueprint_id=blueprint.pk,
        step="orden_ausente_del_broker",
        exc=RuntimeError(f"la orden {blueprint.broker_order_id} ya no existe en el broker"),
    )


def run_sync(service: AlpacaService | None = None) -> dict[str, int]:
    """Reconciliación idempotente con el broker. Devuelve stats del run."""
    svc = service or AlpacaService()
    # L2-A1: solo cierra quien crea — el servicio inyectado es del caller
    # (el dashboard lo reutiliza para la cuenta tras el espejo).
    owns = service is None
    try:
        return _reconcile(svc)
    finally:
        if owns:
            svc.close()


def _reconcile(service: AlpacaService) -> dict[str, int]:
    stats: dict[str, int] = {
        "synced": 0,
        "filled": 0,
        "closed": 0,
        "oco": 0,
        "fills": 0,
        "errors": 0,
        "unknown": 0,
        "exits": 0,
        "oco_canceled": 0,
        "re_shielded": 0,
        "orphans_purged": 0,
    }
    alert_lines: list[str] = []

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

    # --- fase 1: red sin locks (batch paginado + aislada por póliza) ---
    batch_ok = False
    broker_state: dict[uuid.UUID, Order] = {}
    try:
        # nested=True: las piernas del OCO viajan como modelos completos —
        # el Vigía identifica TP/SL sin HTTP extra.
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
    raw_activities: list[dict] = []
    try:
        # Se traen todos los fills (la cuenta es dedicada) y se filtra
        # client-side: la query con ~100 order_ids 422ea en Alpaca.
        after = dj_timezone.now() - timedelta(days=ACTIVITIES_WINDOW_DAYS)
        raw_activities = service.get_trade_activities(after=after)
        for activity in raw_activities:
            activity_order = uuid.UUID(str(activity["order_id"]))
            if activity_order in broker_state:
                activities_by_order.setdefault(activity_order, []).append(activity)
    except Exception as exc:  # aislamiento por diseño
        stats["errors"] += 1
        logger.warning("activities falló: %s", exc)

    # F76-bis (auditoría de producción): las piernas del OCO-advanced llegan
    # VACÍAS pese a nested=True, y el id guardado del parent es la pata limit —
    # una salida por SL cancela el parent sin dejar pierna filled. La verdad
    # material de una salida: el ÚLTIMO FILL VENDEDOR del símbolo + la
    # POSICIÓN REAL del broker. Red de _watch_oco: sin ella, las salidas SL
    # se re-escudan sobre cadáveres y las TP mueren en BrokerProtocolError.
    sell_fills: dict[str, dict] = {}
    for activity in raw_activities:
        if str(activity.get("side", "")) != "sell":
            continue
        symbol = str(activity.get("symbol", ""))
        prev = sell_fills.get(symbol)
        if prev is None or str(activity["transaction_time"]) > str(prev["transaction_time"]):
            sell_fills[symbol] = activity

    positions_by_symbol: dict[str, dict] | None = None
    try:
        positions_by_symbol = {pos["symbol"]: pos for pos in service.get_positions()}
    except Exception as exc:  # aislamiento: None = degradar a re-escudo (sin
        # verdad de posición jamás se fingen salidas)
        events.record_error(
            company=None, ticker="batch", blueprint_id=None, step="get_positions", exc=exc
        )
        stats["errors"] += 1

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
        # EL ESCUDO TAMBIÉN ES NUESTRO (lección de la purga en producción):
        # los padres OCO son órdenes top-level con id propio — jamás huérfanos.
        known_ids.update(
            TradeBlueprint.objects.exclude(broker_oco_order_id=None).values_list(
                "broker_oco_order_id", flat=True
            )
        )
        purge_grace = timedelta(minutes=ORPHAN_PURGE_GRACE_MINUTES)
        for order_id, order in broker_state.items():
            if order_id in known_ids:
                continue
            if status_str(order.status) not in OPEN_BROKER_STATUSES:
                continue  # terminal: el broker ya la archivó, no es riesgo
            ticker = getattr(order, "symbol", "?")
            # L5-1 (decreto): la carrera emit→save vive SEGUNDOS. Una orden
            # ABIERTA sin dueño con edad > gracia es un huérfano de crash —
            # se aniquila (cancel 404-tolerante) y queda evento inmutable.
            created_at = getattr(order, "created_at", None)
            if created_at is not None and dj_timezone.is_naive(created_at):
                created_at = dj_timezone.make_aware(created_at)
            age = dj_timezone.now() - created_at if created_at is not None else None
            if age is not None and age > purge_grace:
                try:
                    service.cancel_order(order_id)
                except Exception as exc:  # el broker sangra: reintenta el próximo run
                    stats["errors"] += 1
                    _isolation_error(blueprint=None, step="orphan_purge", exc=exc, ticker=ticker)
                    continue
                events.record_event(
                    kind=SystemEvent.Kind.ERROR,
                    company=None,
                    message=(
                        f"{ticker}: orden huérfana PURGADA ({order_id}) — abierta "
                        f"sin dueño desde hace {int(age.total_seconds() // 60)} min "
                        "(purga por edad L5-1)"
                    ),
                    payload={"ticker": ticker, "broker_order_id": str(order_id)},
                    dedup_key=f"ORPHAN_PURGED:{order_id}",
                )
                stats["orphans_purged"] += 1
                continue
            ticker = getattr(order, "symbol", "?")
            created = events.record_event(
                kind=SystemEvent.Kind.ERROR,
                company=None,
                message=(
                    f"ORDEN DESCONOCIDA en la cuenta: {order_id} "
                    f"({ticker}, {status_str(order.status)}) — huérfana "
                    "sin blueprint. Requiere decisión del operador."
                ),
                payload={
                    "broker_order_id": str(order_id),
                    "symbol": ticker,
                    "broker_status": status_str(order.status),
                },
                dedup_key=f"BROKER:unknown:{order_id}",
            )
            if created:
                stats["unknown"] += 1
                alert_lines.append(f"⚠️ ORDEN DESCONOCIDA {ticker} ({order_id}) — revisar")

    # --- fase 2: transacciones cortas de solo-escritura ---
    oco_pending: list[TradeBlueprint] = []
    re_shield_pending: list[TradeBlueprint] = []
    for blueprint in open_blueprints:
        broker_order = broker_state.get(blueprint.broker_order_id)
        if broker_order is None and batch_ok and _record_missing_order(blueprint):
            stats["errors"] += 1
        if broker_order is None:
            continue  # batch caído: ya quedó en el agregado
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
                # L3-1: una orden CANCELLED con fill ≥ 1 dejó acciones REALES
                # en el broker (fill parcial) — la verdad es FILLED: el Vigía
                # las escuda (OCO + lote) y jamás se mutilan.
                if mapped == "CANCELLED" and (locked.broker_filled_qty or 0) >= 1:
                    mapped = "FILLED"
                if mapped == "FILLED" and locked.order_status != "FILLED":
                    locked.order_status = TradeBlueprint.OrderStatus.FILLED
                    stats["filled"] += 1
                    alert_lines.append(
                        f"✅ FILL {ticker} {locked.broker_filled_qty}"
                        f"@{locked.broker_filled_avg_price} — póliza en el mercado"
                    )
                elif mapped in ("CANCELLED", "REJECTED") and locked.order_status not in (
                    "CANCELLED",
                    "REJECTED",
                ):
                    locked.order_status = mapped
                    events.record_event(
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
                        events.record_event(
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
                    continue

                # B.2: asimilación retroactiva — FILLED con OCO ya vivo y
                # sin lote (fills heredados del entorno paper) nace su Position.
                if (
                    locked.order_status == TradeBlueprint.OrderStatus.FILLED
                    and locked.broker_oco_order_id is not None
                    and locked.position_id is None  # ty: ignore[unresolved-attribute]
                ):
                    _assimilate_position(locked)

                if (
                    locked.order_status == TradeBlueprint.OrderStatus.FILLED
                    and locked.broker_oco_order_id is None
                    and locked.broker_filled_qty
                    and locked.broker_filled_qty < 1
                ):
                    # F4-2: fill fraccional = posición DESNUDA (sin OCO posible
                    # por guard de cantidad) — jamás silencio ante exposición.
                    ticker = locked.outcome.verdict.company.ticker
                    if events.record_error(
                        company=locked.outcome.verdict.company,
                        ticker=ticker,
                        blueprint_id=locked.pk,
                        step="fill_fraccional_sin_escudo",
                        exc=RuntimeError(
                            f"fill fraccional {locked.broker_filled_qty} "
                            f"@{locked.broker_filled_avg_price} sin protección OCO "
                            "— exposición desnuda, requiere decisión del operador"
                        ),
                    ):
                        stats["errors"] += 1
                        alert_lines.append(
                            f"🚨 {ticker}: fill fraccional DESNUDO "
                            f"({locked.broker_filled_qty}) sin OCO"
                        )

                _watch_oco(
                    locked,
                    broker_state,
                    stats,
                    alert_lines,
                    re_shield_pending,
                    sell_fills=sell_fills,
                    positions_by_symbol=positions_by_symbol,
                )
        except Exception as exc:  # aislamiento por diseño
            stats["errors"] += 1
            _isolation_error(blueprint, "reconcile", exc)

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
                    _assimilate_position(locked)
                    locked.save(
                        update_fields=[
                            "broker_oco_order_id",
                            "position",
                            "updated_at",
                        ]
                    )
                    events.record_event(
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
            _isolation_error(blueprint, "submit_oco", exc)

    # --- fase 3.5: auto-re-escudo (L4-2) — la desnudez se cura en ≤15 min ---
    for blueprint in re_shield_pending:
        ticker = blueprint.outcome.verdict.company.ticker
        old_oco = blueprint.broker_oco_order_id
        try:
            # cid versionado por la cadena: reusar ':oco' haría que Alpaca
            # devuelva el OCO cancelado (dedup) — un escudo fantasma.
            new_oco = service.submit_oco(
                blueprint,
                qty=blueprint.broker_filled_qty,
                cid_suffix=f":oco:{old_oco}",
            )
            with transaction.atomic():
                locked = TradeBlueprint.objects.select_for_update().get(pk=blueprint.pk)
                if locked.oco_resolved_at is not None or locked.broker_oco_order_id != old_oco:
                    # carrera: el estado cambió durante el vuelo — huérfano,
                    # rollback B2 (la orden no puede quedar viva sin dueño).
                    service.cancel_order(new_oco.id)
                    events.record_event(
                        kind=SystemEvent.Kind.ERROR,
                        company=locked.outcome.verdict.company,
                        message=(
                            f"{ticker}: OCO de re-escudo huérfano cancelado "
                            f"({new_oco.id}) — el estado cambió durante el vuelo"
                        ),
                        payload={"ticker": ticker, "broker_order_id": str(new_oco.id)},
                        dedup_key=f"BROKER:orphan:{new_oco.id}",
                    )
                    stats["errors"] += 1
                    continue
                locked.broker_oco_order_id = new_oco.id
                locked.broker_oco_status = status_str(new_oco.status)
                locked.last_synced_at = dj_timezone.now()
                locked.save(
                    update_fields=[
                        "broker_oco_order_id",
                        "broker_oco_status",
                        "last_synced_at",
                        "updated_at",
                    ]
                )
                events.record_event(
                    kind=SystemEvent.Kind.TACTICS,
                    company=locked.outcome.verdict.company,
                    message=(
                        f"{ticker}: 🔒 RE-ESCUDO — OCO huérfano re-emitido "
                        f"({old_oco} → {new_oco.id}) con sl/tp vigentes "
                        "(auto-curación L4-2)"
                    ),
                    payload={
                        "ticker": ticker,
                        "blueprint": str(locked.pk),
                        "old_oco": str(old_oco),
                    },
                    dedup_key=f"RESHIELD:{new_oco.id}",
                )
                stats["re_shielded"] += 1
                alert_lines.append(f"🔒 {ticker}: escudo re-emitido automáticamente")
        except Exception as exc:  # aislamiento por diseño
            stats["errors"] += 1
            _isolation_error(blueprint, "re-escudo", exc)

    # --- alerta al operador: solo si hubo ejecuciones (silencio absoluto
    # en corridas sin eventos). CLI y endpoint comparten este canal (Q2). ---
    if alert_lines:
        try:
            # import tardío: los tests parchean la frontera (alerts) y el
            # autouse del conftest cubre así TODAS las llamadas del Vigía.
            from apps.core.services.alerts import send_telegram_alert

            send_telegram_alert("🛡️ VIGÍA ALPACA\n" + "\n".join(alert_lines))
        except Exception:  # best-effort: el trabajo ya está persistido
            logger.exception("telegram del vigía falló (trabajo preservado)")

    return stats


def _assimilate_position(locked: TradeBlueprint) -> None:
    """B.2 — Conciencia de Cartera: el lote nace con el escudo.

    Idempotente por guard del FK: una póliza = un lote, jamás duplicado.
    Doctrina F4-2 intacta: el fill fraccional DESNUDO jamás asimila (sin
    OCO no hay lote del sistema — el operador decide su destino)."""
    if locked.position_id is not None or locked.broker_filled_avg_price is None:  # ty: ignore[unresolved-attribute]
        return
    # B4-2: colisión con lote manual preexistente del mismo ticker — la
    # asimilación procede (la verdad del sistema) pero DELATA una sola vez:
    # los caps podrían duplicar la exposición; decide el operador.
    if Position.objects.filter(
        company=locked.outcome.verdict.company,
        status=Position.Status.ACTIVE,
        blueprints__isnull=True,
    ).exists():
        ticker = locked.outcome.verdict.company.ticker
        events.record_event(
            kind=SystemEvent.Kind.TACTICS,
            company=locked.outcome.verdict.company,
            message=(
                f"{ticker}: lote manual ACTIVE preexistente — la asimilación "
                "autónoma crea un segundo lote (caps podrían duplicar exposición)"
            ),
            payload={"ticker": ticker, "blueprint": str(locked.pk)},
            dedup_key=f"CARTERA:colision:{ticker}",
        )
    locked.position = Position.objects.create(
        company=locked.outcome.verdict.company,
        shares=locked.broker_filled_qty,
        average_buy_price=locked.broker_filled_avg_price,
        entry_date=dj_timezone.localdate(),
        status=Position.Status.ACTIVE,
    )
    # El FK se persiste aquí: el guard de _watch_oco puede hacer return
    # temprano sin save — el lote nace atado a su póliza, jamás en memoria.
    locked.save(update_fields=["position", "updated_at"])


_LEGS_UNFILLABLE = {"canceled", "held", "rejected", "expired"}


def _legs_unfillable(oco: Order) -> bool:
    """La verdad de las piernas: un OCO en pending_cancel con TODAS las
    piernas no llenables (held/canceled/rejected/expired) está muerto para
    efectos prácticos — Alpaca papel congela la cancelación de OCOs y el
    limbo jamás se asienta solo."""
    legs = oco.legs or []
    if not legs:
        return False  # sin piernas que oponer: escudo aún vivo, se respeta
    return all(status_str(leg.status) in _LEGS_UNFILLABLE for leg in legs)


def _watch_oco(
    locked: TradeBlueprint,
    broker_state: dict[uuid.UUID, Order],
    stats: dict[str, int],
    alert_lines: list[str],
    re_shield_pending: list[TradeBlueprint],
    *,
    sell_fills: dict[str, dict],
    positions_by_symbol: dict[str, dict] | None,
) -> None:
    """M5 — el Vigía: reconcilia el ciclo de vida del OCO de una póliza
    FILLED. Resolución idempotente (guard oco_resolved_at + dedup_key) y
    doctrina intacta: jamás toca Position — el operador registra a mano."""
    if locked.order_status != TradeBlueprint.OrderStatus.FILLED:
        return
    if locked.broker_oco_order_id is None or locked.oco_resolved_at is not None:
        return  # sin OCO que vigilar o ya resuelto: nada que hacer
    oco = broker_state.get(locked.broker_oco_order_id)
    if oco is None:
        return  # fuera del batch: el próximo sync reintenta
    oco_status = status_str(oco.status)
    locked.broker_oco_status = oco_status
    ticker = locked.outcome.verdict.company.ticker

    if oco_status == "filled":
        _resolve_oco(locked, oco, stats, alert_lines, exit_fill=sell_fills.get(ticker))
        locked.save()
        return

    # Terminal sin fill del parent (piernas invisibles del OCO-advanced o
    # salida por la pata SL cuya hermana guardada queda canceled): si la
    # posición YA NO existe en el broker, el OCO completó su trabajo —
    # la salida se resuelve con el último fill vendedor. Solo una posición
    # VIVA convierte un OCO terminal en escudo muerto de verdad → re-escudo
    # (L4-2). Sin verdad de posiciones (fetch caído → None) o sin fill de
    # precio, no se fabrican salidas: el camino antiguo manda.
    if positions_by_symbol is None:
        position_gone = False
    else:
        position = positions_by_symbol.get(ticker)
        position_gone = position is None or Decimal(str(position.get("qty") or 0)) == 0
    exit_fill = sell_fills.get(ticker)
    if (
        oco_status in ("canceled", "expired", "rejected", "pending_cancel")
        and position_gone
        and exit_fill is not None
    ):
        _resolve_oco(locked, oco, stats, alert_lines, exit_fill=exit_fill)
        locked.save()
        return

    if oco_status == "pending_cancel" and _legs_unfillable(oco):
        # El limbo de papel de Alpaca (hallazgo en producción): parent
        # pending_cancel con piernas held = escudo congelado que jamás se
        # asentará — la verdad de las piernas manda: muerto para efectos
        # prácticos → el re-escudo (abajo) cura. Si el viejo llenara igual,
        # el race-check del re-escudo cancela al huérfano (patrón B2).
        if events.record_error(
            company=locked.outcome.verdict.company,
            ticker=ticker,
            blueprint_id=locked.pk,
            step="oco_canceled",
            exc=RuntimeError(
                f"el OCO {locked.broker_oco_order_id} en pending_cancel con "
                "piernas no llenables — escudo en limbo, re-escudo automático (L4-2)"
            ),
        ):
            stats["oco_canceled"] += 1
        alert_lines.append(f"🚨 {ticker}: OCO en LIMBO pending_cancel — re-escudando")
        re_shield_pending.append(locked)
    elif oco_status in ("canceled", "expired", "rejected"):
        if events.record_error(
            company=locked.outcome.verdict.company,
            ticker=ticker,
            blueprint_id=locked.pk,
            step="oco_canceled",
            exc=RuntimeError(
                f"el OCO {locked.broker_oco_order_id} terminó en {oco_status} "
                "sin resolver: posición SIN escudo — re-escudo automático (L4-2)"
            ),
        ):
            stats["oco_canceled"] += 1
        # L4-2 (decreto): delata Y cura — el re-escudo nace FUERA del lock
        # (fase 3.5) con sl/tp vigentes y cid versionado por cadena.
        alert_lines.append(f"🚨 {ticker}: OCO {oco_status} SIN RESOLVER — posición sin escudo")
        re_shield_pending.append(locked)
    locked.save()


def _resolve_oco(
    locked: TradeBlueprint,
    oco: Order,
    stats: dict[str, int],
    alert_lines: list[str],
    *,
    exit_fill: dict | None = None,
) -> None:
    ticker = locked.outcome.verdict.company.ticker
    legs = oco.legs or []
    filled_leg = next((leg for leg in legs if status_str(leg.status) == "filled"), None)
    exit_source = "legs"
    occurred = None
    if filled_leg is not None:
        exit_kind = "TP" if status_str(filled_leg.order_type) == "limit" else "SL"
        exit_price = (
            Decimal(str(filled_leg.filled_avg_price))
            if filled_leg.filled_avg_price is not None
            else Decimal(str(filled_leg.limit_price or filled_leg.stop_price))
        )
        occurred = filled_leg.filled_at
    elif exit_fill is not None:
        # Bug 3 de la auditoría (DV): nested=True no anida las piernas del
        # OCO-advanced — el último fill vendedor del símbolo ES la salida.
        # exit_kind por precio contra el tp congelado (auditable en payload).
        fields = activity_fields(exit_fill)
        exit_price = fields["price"]
        exit_kind = "TP" if exit_price >= locked.tp_price else "SL"
        occurred = fields["occurred_at"]
        exit_source = "activity_fallback"
    else:
        raise BrokerProtocolError(
            f"OCO {locked.broker_oco_order_id} llenó pero ninguna pierna reporta fill"
        )
    entry = locked.broker_filled_avg_price
    pnl_pct = f"{(exit_price - entry) / entry * 100:+.2f}%" if entry else "entrada desconocida"
    # Icono de signo para el digest: el operador lee el balance de la tanda
    # de un vistazo (🟢 ganancia / 🔴 pérdida / ⚪ entrada desconocida).
    icon = "🟢" if pnl_pct.startswith("+") else ("🔴" if pnl_pct.startswith("-") else "⚪")
    locked.exit_kind = exit_kind
    locked.exit_price = exit_price
    locked.oco_resolved_at = occurred or dj_timezone.now()
    if locked.position_id is not None and locked.position.status == Position.Status.ACTIVE:  # ty: ignore[unresolved-attribute]
        locked.position.status = Position.Status.CLOSED
        locked.position.save(update_fields=["status", "updated_at"])
    events.record_event(
        kind=SystemEvent.Kind.TACTICS,
        company=locked.outcome.verdict.company,
        message=(
            f"{ticker}: {'📈 SALIDA TP' if exit_kind == 'TP' else '🛑 SALIDA SL'} "
            f"{exit_price} (entrada {entry}, {pnl_pct}) — póliza resuelta en el "
            "broker. Lote Position CLOSED (doctrina B.2: cartera autónoma)."
        ),
        payload={
            "ticker": ticker,
            "blueprint": str(locked.pk),
            "oco_order_id": str(locked.broker_oco_order_id),
            "exit_kind": exit_kind,
            "exit_price": str(exit_price),
            "pnl_pct": pnl_pct,
            "exit_source": exit_source,
        },
        dedup_key=f"BROKER:oco:{locked.broker_oco_order_id}",
    )
    stats["exits"] += 1
    alert_lines.append(f"{ticker}: {icon} SALIDA {exit_kind} {exit_price} ({pnl_pct})")


def _isolation_error(
    blueprint: TradeBlueprint | None,
    step: str,
    exc: Exception,
    ticker: str | None = None,
) -> bool:
    """ERROR con dedup: mismo póliza+step+error = un solo evento en el ledger."""
    company = blueprint.outcome.verdict.company if blueprint else None
    return events.record_error(
        company=company,
        ticker=ticker or (company.ticker if company else "?"),
        blueprint_id=blueprint.pk if blueprint else None,
        step=step,
        exc=exc,
    )
