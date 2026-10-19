"""El Escudo Dinámico (B.4): trailing stop cuantitativo con trinquete.

Evaluación semanal de las posiciones FILLED con OCO vivo. Si el precio
avanzo >= TRIGGERxATR sobre la entrada real, el escudo avanza:
SL = precio - DISTANCE*ATR y TP = precio + RR*nueva_distancia.

TRINQUETE INNEGOCIABLE (decreto del operador): new_sl > sl_price y
new_tp > tp_price, AMBOS. Jamás se relaja un stop para darle respiro a un
perdedor: las pérdidas se cortan, las ganancias se blindan.
"""

from __future__ import annotations

import logging
from decimal import ROUND_DOWN, Decimal
from typing import Any

from django.db import transaction
from django.utils import timezone as dj_timezone

from apps.broker import events
from apps.broker.alpaca_service import AlpacaService, status_str
from apps.core.models import SystemEvent
from apps.market.models import DailyPrice
from apps.tactics.models import TradeBlueprint
from apps.tactics.services.sizing import RR_MIN

logger = logging.getLogger(__name__)


def _is_rate_limited(exc: Exception) -> bool:
    """HTTP 429 del broker: throttling real, no ruido transitorio. Reintentar
    en caliente = auto-penalización (L4-1)."""
    return 429 in (getattr(exc, "code", None), getattr(exc, "status_code", None))


TRAIL_TRIGGER = Decimal("2.00")  # avance >= 2xATR activa el trinquete
TRAIL_DISTANCE = Decimal("2.00")  # nuevo SL = precio - 2xATR
_RETRY_SUBMIT = 2  # una re-tirada inmediata: el escudo jamás queda desnudo por un toque


TRAIL_PRICE_MAX_AGE_DAYS = 5  # fines de semana/festivos; bloquea datos de días


def _price(ticker: str) -> Decimal | None:
    """Último close SOLO si es fresco (auditoría 2026-10-19).

    Los precios solo se ingieren al evaluar una empresa: el 16-oct el trail
    usaba el close del 11-oct (8 días). Un trinquete sobre precio caduco
    mueve el escudo con información muerta — mejor saltar y avisar.
    """
    from django.utils import timezone

    close = DailyPrice.objects.filter(company__ticker=ticker).order_by("-trade_date").first()
    if close is None or not close.close or close.close <= 0:
        return None
    age_days = (timezone.now().date() - close.trade_date).days
    if age_days > TRAIL_PRICE_MAX_AGE_DAYS:
        logger.warning(
            "trailing: %s sin precio fresco (%s, %d días) — sin trinquete",
            ticker,
            close.trade_date,
            age_days,
        )
        return None
    return Decimal(str(close.close))


def run_trailing(service: AlpacaService | None = None) -> dict[str, Any]:
    svc = service or AlpacaService()
    owns = service is None
    try:
        return _trail(svc)
    finally:
        if owns:
            svc.close()


def _trail(svc: AlpacaService) -> dict[str, Any]:
    stats: dict[str, Any] = {"checked": 0, "trailing": 0, "skipped": 0, "errors": 0}
    alert_lines: list[str] = []

    for blueprint in TradeBlueprint.objects.filter(
        order_status=TradeBlueprint.OrderStatus.FILLED,
        oco_resolved_at__isnull=True,
        broker_oco_order_id__isnull=False,
    ).select_related("outcome__verdict__company"):
        stats["checked"] += 1
        ticker = blueprint.outcome.verdict.company.ticker
        price = _price(ticker)
        atr = blueprint.atr_value
        entry = blueprint.broker_filled_avg_price or blueprint.entry_price
        if price is None or atr is None or atr <= 0 or entry is None or entry <= 0:
            stats["skipped"] += 1  # sin datos: jamás se inventa
            continue
        advance = price - entry
        if advance < TRAIL_TRIGGER * atr:
            stats["skipped"] += 1
            continue

        new_sl = (price - TRAIL_DISTANCE * atr).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
        new_tp = (price + RR_MIN * (price - new_sl)).quantize(
            Decimal("0.0001"), rounding=ROUND_DOWN
        )
        # TRINQUETE: el avance del escudo exige mejorar AMBOS niveles — un
        # movimiento parcial jamás ocurre (atomicidad del escudo).
        if new_sl <= blueprint.sl_price or new_tp <= blueprint.tp_price:
            stats["skipped"] += 1
            continue

        try:
            _move_shield(svc, blueprint, new_sl, new_tp, stats, alert_lines)
        except Exception as exc:
            stats["errors"] += 1
            events.record_error(
                company=blueprint.outcome.verdict.company,
                ticker=ticker,
                blueprint_id=blueprint.pk,
                step="trailing",
                exc=exc,
            )
            if _is_rate_limited(exc):
                # L4-1: la tormenta aborta la corrida ENTERA — las posiciones
                # restantes jamás se tocan (sus escudos viven: los cancels
                # fallidos no desnudan) y el próximo ciclo reintenta.
                events.record_error(
                    company=blueprint.outcome.verdict.company,
                    ticker=ticker,
                    blueprint_id=blueprint.pk,
                    step="trailing_rate_limited",
                    exc=exc,
                )
                break

    if alert_lines:
        try:
            # import tardío: los tests parchean la frontera (alerts)
            from apps.core.services.alerts import send_telegram_alert

            send_telegram_alert("🛡️ ESCUDO DINÁMICO\n" + "\n".join(alert_lines))
        except Exception:
            logger.exception("telegram del escudo falló (trabajo preservado)")

    return stats


def _move_shield(
    svc: AlpacaService,
    blueprint: TradeBlueprint,
    new_sl: Decimal,
    new_tp: Decimal,
    stats: dict[str, Any],
    alert_lines: list[str],
) -> None:
    """Cancel-then-reattach: el OCO viejo muere, el nuevo (con niveles
    adelantados y cid versionado :oco2) nace. Fallo del re-submit → error
    delatado y la póliza re-qualifica el próximo run; un 422 al cancelar
    significa que la salida YA ocurrió — el Vigía la resuelve, no tocamos
    nada."""
    ticker = blueprint.outcome.verdict.company.ticker
    old_oco = blueprint.broker_oco_order_id
    svc.cancel_order(old_oco)  # 422 "already filled" → re-lanza: exit hecho

    bp_view = blueprint
    bp_view.sl_price, bp_view.tp_price = new_sl, new_tp  # el nuevo OCO nace adelantado
    # cid VERSIONADO por cadena (L3 del test): reusar ":oco" haría que Alpaca
    # devuelva el OCO CANCELADO por dedup — un escudo fantasma, desnudez
    # silenciosa. Cada eslabón deriva el cid del OCO que reemplaza.
    versioned_suffix = f":oco:{old_oco}"
    order = None
    for attempt in range(_RETRY_SUBMIT):
        try:
            order = svc.submit_oco(
                bp_view, qty=blueprint.broker_filled_qty, cid_suffix=versioned_suffix
            )
            break
        except Exception as exc:
            if _is_rate_limited(exc):
                # L4-1: 429 no se reintenta en caliente (auto-penalización) —
                # fail-fast: el Vigía re-escudará en el próximo pase.
                events.record_error(
                    company=blueprint.outcome.verdict.company,
                    ticker=ticker,
                    blueprint_id=blueprint.pk,
                    step="trailing_resubmit",
                    exc=exc,
                )
                stats["errors"] += 1
                return
            if attempt == _RETRY_SUBMIT - 1:
                events.record_error(
                    company=blueprint.outcome.verdict.company,
                    ticker=ticker,
                    blueprint_id=blueprint.pk,
                    step="trailing_resubmit",
                    exc=exc,
                )
                stats["errors"] += 1
                return  # sin re-marca a medias; el Vigía delatará "SIN ESCUDO"
    if order is None:  # ty: inalcanzable por el return, pero la unión es None
        return

    with transaction.atomic():
        locked = TradeBlueprint.objects.select_for_update().get(pk=blueprint.pk)
        if locked.oco_resolved_at is not None or locked.broker_oco_order_id != old_oco:
            # carrera: la salida resolvió o el escudo cambió bajo nuestras
            # espaldas — el OCO recién nacido es huérfano: rollback B2.
            svc.cancel_order(order.id)
            events.record_event(
                kind=SystemEvent.Kind.ERROR,
                company=locked.outcome.verdict.company,
                message=(
                    f"{ticker}: OCO huérfano del trailing cancelado ({order.id}) "
                    "— el estado cambió durante el vuelo"
                ),
                payload={"ticker": ticker, "broker_order_id": str(order.id)},
                dedup_key=f"BROKER:orphan:{order.id}",
            )
            stats["errors"] += 1
            return
        locked.broker_oco_order_id = order.id
        locked.broker_oco_status = status_str(order.status)
        locked.sl_price = new_sl
        locked.tp_price = new_tp
        locked.last_synced_at = dj_timezone.now()
        locked.save(
            update_fields=[
                "broker_oco_order_id",
                "broker_oco_status",
                "sl_price",
                "tp_price",
                "last_synced_at",
                "updated_at",
            ]
        )
        events.record_event(
            kind=SystemEvent.Kind.TACTICS,
            company=locked.outcome.verdict.company,
            message=(
                f"{ticker}: 🛡️ TRAILING — SL → {new_sl} · TP → {new_tp} "
                f"(escudo avanzado, OCO {old_oco} → {order.id})"
            ),
            payload={
                "ticker": ticker,
                "blueprint": str(locked.pk),
                "new_sl": str(new_sl),
                "new_tp": str(new_tp),
                "old_oco": str(old_oco),
            },
            dedup_key=f"TRAIL:{order.id}",
        )
        stats["trailing"] += 1
        alert_lines.append(f"🛡️ {ticker}: escudo avanzado — SL → {new_sl} · TP → {new_tp}")
