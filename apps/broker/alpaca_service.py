"""Adapter Alpaca (Fase A.1) — el único módulo que conoce al broker.

Brazo tonto por doctrina: traduce pólizas ya decididas a órdenes LIMIT y
reporta la realidad del broker. Nada de lógica de negocio vive aquí (la
máquina de estados y el heat son de tactics; las decisiones, del engine).

Kill-switch: sin ALPACA_PAPER=True y credenciales, toda operación crashea
con ImproperlyConfigured. La URL live NO existe en este módulo.

LEY FUNDACIONAL (veredicto B8 del operador): el dashboard de Alpaca es
SOLO LECTURA para el humano. Django es la ÚNICA fuente de verdad — el
sistema no mapea `replaced` ni persigue `replaced_by` (YAGNI: cero código
para un acto de insubordinación contra el sistema). Toda orden de la
cuenta pertenece al sistema; una orden abierta sin blueprint es huérfana
y el sync la delata en el ledger.

Nota de SDK (alpaca-py 0.44): TradingClient no envuelve el endpoint de
activities — get_trade_activities lo consulta vía httpx con la misma auth
APCA (schema validado contra la spec oficial de Alpaca).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, ROUND_UP, Decimal, InvalidOperation
from typing import Any

import httpx
from alpaca.common.exceptions import APIError
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderClass, OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.models import Order
from alpaca.trading.requests import (
    GetOrdersRequest,
    LimitOrderRequest,
    StopLossRequest,
    TakeProfitRequest,
)
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils.dateparse import parse_datetime

PAPER_BASE_URL = "https://paper-api.alpaca.markets"

# Namespace determinista: el mismo blueprint produce el mismo
# client_order_id en cualquier proceso (re-emisión = orden existente).
_BLUEPRINT_NS = uuid.uuid5(uuid.NAMESPACE_URL, "slow-investor:blueprints")

# Mapa Alpaca -> máquina inmutable de TradeBlueprint (D1: sin estados nuevos).
_STATUS_MAP = {
    "new": "PLACED",
    "accepted": "PLACED",
    "pending_new": "PLACED",
    "pending_replace": "PLACED",
    "pending_cancel": "PLACED",
    "done_for_day": "PLACED",
    "held": "PLACED",
    # suspended/stopped pueden reanudarse: seguir vigilando (un CANCELLED
    # prematuro enterraría la póliza con un fill invisible después).
    "stopped": "PLACED",
    "suspended": "PLACED",
    "filled": "FILLED",
    "canceled": "CANCELLED",
    "expired": "CANCELLED",
    "rejected": "REJECTED",
}


# El resto de estados del broker (replaced, calculated...) se archivan solos.
OPEN_BROKER_STATUSES = frozenset(_STATUS_MAP) - {"filled", "canceled", "expired", "rejected"}


def map_broker_status(broker_status: str) -> str | None:
    """Estado crudo del broker → OrderStatus de la póliza (None = ignorar)."""
    return _STATUS_MAP.get(str(broker_status).lower())


def status_str(status: Any) -> str:
    """Estado del SDK a string canónico. alpaca-py devuelve enums
    (str() da 'OrderStatus.NEW' — rompe el mapa y ensucia la DB)."""
    value = getattr(status, "value", status)
    return str(value).lower()


# Restricción del broker (42210000): sin sub-penny en símbolos >= $1.
# Ponytail: 2dp universal — válido siempre; passthrough sub-penny solo si
# algún día la precisión importa en símbolos < $1.
_PENNY = Decimal("0.01")


def _penny(price: Decimal, rounding: str) -> float:
    """Precio válido para Alpaca en la dirección conservadora: la entrada y
    el TP JAMÁS pagan más (ROUND_DOWN), el SL JAMÁS se aleja (ROUND_UP)."""
    return float(Decimal(price).quantize(_PENNY, rounding=rounding))


def client_order_id(blueprint_id: uuid.UUID, suffix: str = "") -> uuid.UUID:
    """Id determinista por póliza: re-enviar la misma póliza no duplica orden."""
    return uuid.uuid5(_BLUEPRINT_NS, f"{blueprint_id}{suffix}")


class BrokerProtocolError(Exception):
    """La respuesta del broker no cuadra con el contrato esperado."""


def _as_order(response: Order | dict[str, Any]) -> Order:
    """El SDK anota Order | dict (variantes no-JSON de la API); la llamada
    estándar siempre devuelve el modelo pydantic. Excepción explícita: un
    assert desaparece con python -O y dejaría pasar el dict."""
    if isinstance(response, dict):
        raise BrokerProtocolError(f"respuesta inesperada del broker: {list(response)}")
    return response


def _require_paper_config() -> None:
    if not settings.ALPACA_PAPER:
        raise ImproperlyConfigured(
            "kill-switch Alpaca: ALPACA_PAPER debe ser True para operar (fase A.1)"
        )
    if not (settings.ALPACA_KEY_ID and settings.ALPACA_SECRET_KEY):
        raise ImproperlyConfigured(
            "kill-switch Alpaca: ALPACA_KEY_ID/ALPACA_SECRET_KEY no configurados"
        )


def _account_money(name: str, raw: Any) -> Decimal:
    """Casteo estricto del Tesoro (hardening B.1): la frontera del broker
    jamás admite None, vacío, no-numérico ni no-finito (nan/inf/1e999
    parsean como Decimal válido y envenenan aritmética futura). Toda
    anomalía = error de dominio con el campo nombrado — jamás un
    InvalidOperation crudo dejando trazas ilegibles."""
    display = str(raw)[:40]
    if raw is None or not str(raw).strip():
        raise BrokerProtocolError(f"campo de cuenta ilegible: {name}={display!r}")
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        raise BrokerProtocolError(f"campo de cuenta ilegible: {name}={display!r}") from None
    if not value.is_finite():
        raise BrokerProtocolError(f"campo de cuenta ilegible: {name}={display!r}")
    return value


class AlpacaService:
    """Envoltorios finos sobre TradingClient. Sin estado, sin decisiones."""

    def __init__(self) -> None:
        _require_paper_config()
        self._client = self._build_client()

    @staticmethod
    def _build_client() -> TradingClient:
        """Seam único para tests: inyectar un cliente fake sin tocar la red."""
        return TradingClient(
            api_key=settings.ALPACA_KEY_ID,
            secret_key=settings.ALPACA_SECRET_KEY,
            paper=True,  # ponytail: ruta live ausente por diseño en A.1
        )

    def submit_order(self, blueprint: Any) -> Order:
        """LIMIT de entrada: TIF congelado en la póliza (RESTING→GTC,
        GENERATED→DAY ya lo decidió el engine — el adapter no opina)."""
        request = LimitOrderRequest(
            symbol=blueprint.outcome.verdict.company.ticker,
            qty=blueprint.shares,
            side=OrderSide.BUY,
            type="limit",
            time_in_force=TimeInForce(blueprint.entry_tif.lower()),
            limit_price=_penny(blueprint.limit_price, ROUND_DOWN),
            client_order_id=str(client_order_id(blueprint.pk)),
        )
        return _as_order(self._client.submit_order(order_data=request))

    def submit_oco(self, blueprint: Any, qty: Decimal | int, cid_suffix: str = ":oco") -> Order:
        """Protección post-fill (doctrina aprobada: OCO en GTC, sin ceder TIF).
        TP LIMIT arriba, SL STOP abajo — la matemática ya está congelada.
        qty fraccional-safe: Decimal como string (sin truncar fills parciales)."""
        request = LimitOrderRequest(
            symbol=blueprint.outcome.verdict.company.ticker,
            qty=str(qty) if isinstance(qty, Decimal) else qty,
            side=OrderSide.SELL,
            type="limit",
            time_in_force=TimeInForce.GTC,
            limit_price=_penny(blueprint.tp_price, ROUND_DOWN),
            order_class=OrderClass.OCO,
            take_profit=TakeProfitRequest(limit_price=_penny(blueprint.tp_price, ROUND_DOWN)),
            stop_loss=StopLossRequest(stop_price=_penny(blueprint.sl_price, ROUND_UP)),
            client_order_id=str(client_order_id(blueprint.pk, cid_suffix)),
        )
        return _as_order(self._client.submit_order(order_data=request))

    def get_orders_all(self) -> list[Order]:
        """Todas las órdenes de la cuenta (abiertas y cerradas). Reemplaza el
        N+1 de get_order por póliza en el sync. Paginación manual: el SDK no
        expone page_token para órdenes — se recorre con `until` sobre
        created_at hasta agotar páginas de 500 (dedup por id por si acaso)."""
        orders_by_id: dict[uuid.UUID, Order] = {}
        until: datetime | None = None
        while True:
            request = GetOrdersRequest(
                status=QueryOrderStatus.ALL,
                limit=500,
                nested=True,  # las piernas del OCO viajan EN el batch — sin
                # ellas _resolve_oco crashearía en su primera salida real y
                # el limbo pending_cancel jamás se curaría (hallazgo L5-prod).
                until=until,
            )
            batch = [
                _as_order(o)
                for o in self._client.get_orders(filter=request)
                if not isinstance(o, str)
            ]
            for order in batch:
                orders_by_id.setdefault(order.id, order)
            if len(batch) < 500:
                break
            oldest = min(order.created_at for order in batch)
            if oldest == until:
                break  # progreso nulo: timestamps empatados en el borde
            # -1µs: re-incluye al oldest (el dedup por id absorbe el solape)
            # y a sus gemelas de timestamp — jamás se salta una orden.
            until = oldest - timedelta(microseconds=1)
        return list(orders_by_id.values())

    def get_positions(self) -> list[dict[str, Any]]:
        """Posiciones reales de la cuenta (espejo read-only, A.2+).
        Proyección plana: el adapter no opina, el espejo cruza."""
        out: list[dict[str, Any]] = []
        for p in self._client.get_all_positions():
            if isinstance(p, str):  # variante anotada por el SDK, jamás real
                raise BrokerProtocolError("posición ilegible del broker")
            out.append(
                {
                    "symbol": str(p.symbol),
                    "qty": Decimal(str(p.qty)),
                    "avg_entry_price": Decimal(str(p.avg_entry_price)),
                    "current_price": (Decimal(str(p.current_price)) if p.current_price else None),
                    "unrealized_pl": (Decimal(str(p.unrealized_pl)) if p.unrealized_pl else None),
                    "unrealized_plpc": (
                        Decimal(str(p.unrealized_plpc)) if p.unrealized_plpc else None
                    ),
                    "market_value": (Decimal(str(p.market_value)) if p.market_value else None),
                    "cost_basis": (Decimal(str(p.cost_basis)) if p.cost_basis else None),
                }
            )
        return out

    def get_account(self) -> dict[str, Any]:
        """Snapshot del Tesoro Real (B.1, read-only): equity/cash/buying_power
        de GET /v2/account. Base del canibalismo (B.3); el motor aún no lee
        de aquí (Riesgo Cero: primero visibilidad, después lógica)."""
        account = self._client.get_account()
        if account is None or isinstance(account, dict):
            raise BrokerProtocolError("cuenta ilegible del broker")
        return {
            "equity": _account_money("equity", account.equity),
            "cash": _account_money("cash", account.cash),
            "buying_power": _account_money("buying_power", account.buying_power),
            "last_equity": _account_money("last_equity", account.last_equity),
        }

    def close(self) -> None:
        """Higiene I/O (L2): cierra la sesión del cliente subyacente.
        Idempotente; el fake de tests no tiene _session → no-op."""
        session = getattr(self._client, "_session", None)
        if session is not None:
            session.close()

    def get_order(self, order_id: uuid.UUID) -> Order:
        """Una orden por id (clasificación post-cancel, L3-1). La verdad
        material tras un DELETE: ¿había fill parcial que preservar?"""
        order = self._client.get_order_by_id(order_id)
        if order is None or isinstance(order, dict):
            raise BrokerProtocolError("orden ilegible del broker")
        return order

    def cancel_order(self, order_id: uuid.UUID) -> None:
        """Cancela una orden (huérfana B2, sacrificio B.3, zombi R7-1).
        Tolerante a 404: ya muerta en el broker = idempotencia de la purga —
        la re-marca local es la única acción pendiente."""
        try:
            self._client.cancel_order_by_id(order_id)
        except APIError as exc:
            if 404 in (getattr(exc, "code", None), getattr(exc, "status_code", None)):
                return
            raise

    def get_trade_activities(self, after: datetime | None = None) -> list[dict[str, Any]]:
        """Fills reales (activity_type=fill) del endpoint /v2/account/activities.
        Sin filtro order_ids: con ~100 órdenes la query 422ea — la cuenta es
        dedicada, se traen todos y el llamador filtra client-side (la dedup por
        activity id ya vive en la DB). after= acota la ventana (el sync pasa
        30 días: margen 2880x sobre la cadencia del cron).

        Paginación por cursor de timestamp (hallazgo producción 2026-09-21):
        el endpoint NO emite header de próxima página — el loop de
        x-next-page-token se congelaba en la primera página de 100 y las
        salidas posteriores eran invisibles para el Vigía (stop-outs sin
        reconciliar, re-escudo 422 en loop). Cada página re-consulta con
        after = timestamp del último item (exclusivo); sin avance en el
        cursor se corta (borde empatado)."""
        activities: list[dict[str, Any]] = []
        cursor = after
        while True:
            params: dict[str, Any] = {
                "activity_types": "FILL",
                "direction": "asc",
                "page_size": 100,
            }
            if cursor:
                params["after"] = cursor.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            response = httpx.get(
                f"{PAPER_BASE_URL}/v2/account/activities",
                params=params,
                headers={
                    "APCA-API-KEY-ID": settings.ALPACA_KEY_ID,
                    "APCA-API-SECRET-KEY": settings.ALPACA_SECRET_KEY,
                },
                timeout=30.0,
            )
            response.raise_for_status()
            batch = response.json()
            if not batch:
                break
            activities.extend(batch)
            if len(batch) < 100:
                break
            last = parse_datetime(str(batch[-1]["transaction_time"]))
            if last is None:
                raise BrokerProtocolError(
                    f"transaction_time ilegible: {batch[-1].get('transaction_time')}"
                )
            if cursor is not None and last <= cursor:
                break  # progreso nulo: el servidor trunca el cursor
            cursor = last
        return activities


def activity_fields(activity: dict[str, Any]) -> dict[str, Any]:
    """Proyección del dict crudo de actividad a columnas del evento."""
    occurred = parse_datetime(str(activity["transaction_time"]))
    if occurred is None:
        raise BrokerProtocolError(f"transaction_time ilegible: {activity.get('transaction_time')}")
    return {
        "order_id": uuid.UUID(str(activity["order_id"])),
        "side": str(activity.get("side", "buy")),
        "qty": Decimal(str(activity["qty"])),
        "price": Decimal(str(activity["price"])),
        "cum_qty": Decimal(str(activity["cum_qty"])),
        "occurred_at": occurred,
        "raw": activity,
    }
