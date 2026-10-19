"""Tests del brazo de ejecución Alpaca (Fase A.1).

Doctrina: hermético total. El TradingClient se sustituye por un fake en el
seam _build_client — el adapter real construye los requests y los tests
verifican exactamente lo que viajaría al broker. El guard _no_real_network
del conftest mata cualquier leak en voz alta.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from alpaca.common.exceptions import APIError
from alpaca.trading.enums import OrderStatus
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone as dj_timezone

from apps.broker.alpaca_service import (
    PAPER_BASE_URL,
    AlpacaService,
    BrokerProtocolError,
    activity_fields,
    client_order_id,
    map_broker_status,
)
from apps.broker.models import BrokerFillEvent
from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.portfolio.models import Position
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.tactics.models import TradeBlueprint
from apps.tactics.services import blueprint as blueprint_svc
from tests.tactics_helpers import make_anchor, make_company, make_prices, make_verdict

PAPER_ENV = override_settings(
    ALPACA_PAPER=True, ALPACA_KEY_ID="test-key", ALPACA_SECRET_KEY="test-secret"
)


class FakeTradingClient:
    """Doble del TradingClient: registra lo que el adapter le pide enviar."""

    def __init__(self) -> None:
        self.submitted: list = []
        self.responses: list = []
        self.canceled: list[uuid.UUID] = []
        self.orders: dict[uuid.UUID, SimpleNamespace] = {}
        self.activities: list[dict] = []
        self.positions: list[SimpleNamespace] = []
        # cuenta por defecto: el Tesoro es real en emit/heartbeat (B.1/B.3) —
        # los tests que necesitan valores específicos la sobreescriben.
        # cuenta por defecto (B.1/B.3 la leen); SimpleNamespace | dict para overrides
        self.account: Any = SimpleNamespace(
            equity="100000.00",
            cash="100000.00",
            buying_power="200000.00",
            last_equity="100000.00",
        )
        self._session: SimpleNamespace | None = None
        self.order_responses: dict[uuid.UUID, SimpleNamespace] = {}
        self._by_cid: dict[str, SimpleNamespace] = {}

    def submit_order(self, order_data):
        cid = str(order_data.client_order_id)
        if cid in self._by_cid:
            return self._by_cid[cid]  # Alpaca dedup: re-emisión = orden existente
        self.submitted.append(order_data)
        response = SimpleNamespace(
            id=uuid.uuid4(),
            client_order_id=order_data.client_order_id,
            status=OrderStatus.PENDING_NEW,
            submitted_at=dj_timezone.now(),
        )
        self.responses.append(response)
        self._by_cid[cid] = response
        return response

    def get_orders(self, filter):
        return list(self.orders.values())

    def get_all_positions(self):
        return list(self.positions)

    def get_account(self):
        return self.account

    def get_order_by_id(self, order_id):
        # default zero-fill: cancel de orden entera sin más (los tests B.3
        # que no siembran respuestas ven el comportamiento pre-L3-1)
        return self.order_responses.get(
            order_id,
            SimpleNamespace(id=order_id, status="canceled", filled_qty="0", filled_avg_price=None),
        )

    def cancel_order_by_id(self, order_id):
        self.canceled.append(uuid.UUID(str(order_id)))


def _company(ticker: str) -> Company:
    return Company.objects.create(ticker=ticker, name=f"{ticker} Corp", exchange="NASDAQ")


def _blueprint_row(
    ticker: str = "BRKR",
    status: str = TradeBlueprint.Status.RESTING,
    company: Company | None = None,
) -> TradeBlueprint:
    company = company or _company(ticker)
    verdict = TribunalVerdict.objects.create(company=company, verdict="BUY")
    outcome = VerdictOutcome.objects.create(verdict=verdict, thesis_state="VIGENTE")
    return TradeBlueprint.objects.create(
        outcome=outcome,
        atr_value=Decimal("1.0000"),
        atr_period=14,
        atr_multiple=Decimal("2.00"),
        entry_price=Decimal("40.0000"),
        fair_value_price=Decimal("43.3000"),
        equity_value=Decimal("100000.00"),
        risk_pct=Decimal("1.00"),
        sl_price=Decimal("37.8000"),
        stop_distance=Decimal("2.2000"),
        tp_price=Decimal("43.3000"),
        shares=14,
        capital_at_risk=Decimal("30.80"),
        position_value=Decimal("560.00"),
        limit_price=Decimal("40.0000"),
        entry_tif="GTC" if status == TradeBlueprint.Status.RESTING else "DAY",
        oco_spec={"oco_tif": "GTC"},
        status=status,
    )


@pytest.fixture(autouse=True)
def _no_telegram(monkeypatch):
    """El Vigía notifica por Telegram al detectar ejecuciones — cero red en
    tests. Los tests de alertas re-parchean encima con captura."""
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: True)


def _inject_fake_client(monkeypatch) -> FakeTradingClient:
    fake = FakeTradingClient()
    monkeypatch.setattr(AlpacaService, "_build_client", staticmethod(lambda: fake), raising=True)
    # El activities real consulta httpx (fuera del seam del client): en tests
    # se alimenta del fake — su proyección se prueba aparte.
    monkeypatch.setattr(
        AlpacaService, "get_trade_activities", lambda self, after=None: fake.activities
    )
    return fake


# --- kill-switch ontológico ---------------------------------------------------


def test_service_init_crashes_without_paper_switch() -> None:
    """ALPACA_PAPER=False = intentar operar sin el switch: crash loud."""
    with (
        override_settings(ALPACA_PAPER=False, ALPACA_KEY_ID="k", ALPACA_SECRET_KEY="s"),
        pytest.raises(ImproperlyConfigured, match="ALPACA_PAPER"),
    ):
        AlpacaService()


def test_service_init_crashes_without_credentials() -> None:
    with (
        override_settings(ALPACA_PAPER=True, ALPACA_KEY_ID="", ALPACA_SECRET_KEY=""),
        pytest.raises(ImproperlyConfigured, match="no configurados"),
    ):
        AlpacaService()


@PAPER_ENV
def test_paper_env_boots_service_on_paper_url(monkeypatch) -> None:
    """Con el switch activo el servicio arranca y solo conoce paper-api.
    Re-pronuncia el _build_client real (el autouse _no_alpaca lo stub-a)."""
    from alpaca.trading.client import TradingClient
    from django.conf import settings

    monkeypatch.setattr(
        AlpacaService,
        "_build_client",
        staticmethod(
            lambda: TradingClient(
                api_key=settings.ALPACA_KEY_ID,
                secret_key=settings.ALPACA_SECRET_KEY,
                paper=True,
            )
        ),
        raising=True,
    )
    AlpacaService()
    assert PAPER_BASE_URL == "https://paper-api.alpaca.markets"


# --- idempotencia estructural ---------------------------------------------------


def test_client_order_id_is_deterministic_per_blueprint() -> None:
    bp_id = uuid.uuid4()
    assert client_order_id(bp_id) == client_order_id(bp_id)
    assert client_order_id(bp_id) != client_order_id(bp_id, ":oco")


def test_map_broker_status_d1_mapping() -> None:
    assert map_broker_status("accepted") == "PLACED"
    assert map_broker_status("filled") == "FILLED"
    assert map_broker_status("canceled") == "CANCELLED"
    assert map_broker_status("expired") == "CANCELLED"
    assert map_broker_status("rejected") == "REJECTED"
    assert map_broker_status("calculated") is None


# --- cuantización penny (restricción del broker: sin sub-penny >= $1) ----------


@PAPER_ENV
def test_emit_orders_rounds_limit_price_to_penny_conservative(db, monkeypatch) -> None:
    """422 sub-penny del broker real: el adapter cuantiza la entrada a penny
    ROUND_DOWN (jamás paga más de lo que la póliza congeló)."""
    bp = _blueprint_row()
    bp.limit_price = Decimal("609.9812")
    bp.save(update_fields=["limit_price"])
    fake = _inject_fake_client(monkeypatch)

    call_command("emit_orders")

    assert len(fake.submitted) == 1
    assert fake.submitted[0].limit_price == 609.98


@PAPER_ENV
def test_submit_oco_rounds_legs_conservatively(db, monkeypatch) -> None:
    """OCO: TP ROUND_DOWN (vende antes, jamás sobre el FV) y SL ROUND_UP
    (dispara antes, jamás aleja el stop — doctrina SL inmutable)."""
    bp = _blueprint_row()
    bp.tp_price = Decimal("43.3077")
    bp.sl_price = Decimal("37.8055")
    bp.broker_filled_qty = Decimal("14.0000")
    fake = _inject_fake_client(monkeypatch)

    from apps.broker.alpaca_service import AlpacaService as Svc

    Svc().submit_oco(bp, qty=14)

    req = fake.submitted[0]
    assert req.take_profit.limit_price == 43.30
    assert req.stop_loss.stop_price == 37.81
    assert req.limit_price == 43.30


# --- emit_orders ----------------------------------------------------------------


@PAPER_ENV
def test_emit_orders_submits_limit_with_frozen_tif(db, monkeypatch) -> None:
    """RESTING→GTC, GENERATED→DAY: LIMIT al precio congelado, client_order_id
    determinista. El adapter real construye el request — el fake solo registra."""
    resting = _blueprint_row(status=TradeBlueprint.Status.RESTING)
    generated = _blueprint_row("BRK2", status=TradeBlueprint.Status.GENERATED)
    fake = _inject_fake_client(monkeypatch)

    call_command("emit_orders")

    by_client = {str(req.client_order_id): req for req in fake.submitted}
    assert len(fake.submitted) == 2
    assert by_client[str(client_order_id(resting.pk))].time_in_force.value == "gtc"
    assert by_client[str(client_order_id(generated.pk))].time_in_force.value == "day"
    entry = by_client[str(client_order_id(resting.pk))]
    assert entry.limit_price == 40.0
    assert entry.qty == 14
    assert entry.side.value == "buy"

    resting.refresh_from_db()
    assert resting.order_status == "PLACED"
    # B.3: la aristocracia de emisión — GENERATED (prioridad máxima) primero
    generated.refresh_from_db()
    assert generated.broker_order_id == fake.responses[0].id
    assert resting.broker_order_id == fake.responses[1].id
    assert resting.client_order_id == client_order_id(resting.pk)
    assert resting.broker_status == "pending_new"
    assert resting.submitted_at is not None
    assert SystemEvent.objects.filter(kind="tactics", message__icontains="PLACED").exists()


@PAPER_ENV
def test_emit_orders_rerun_is_a_noop(db, monkeypatch) -> None:
    """Re-corrida: pólizas ya colocadas jamás re-emiten (idempotencia)."""
    _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    assert len(fake.submitted) == 1
    call_command("emit_orders")
    assert len(fake.submitted) == 1


@PAPER_ENV
def test_emit_orders_marks_rejected_on_4xx(db, monkeypatch) -> None:
    """Rechazo del broker (HTTP 4xx) → REJECTED terminal + evento epitafio."""
    import httpx
    from alpaca.common.exceptions import APIError

    bp = _blueprint_row()
    _inject_fake_client(monkeypatch)

    def raise_unprocessable(self, blueprint):
        request = httpx.Request("POST", PAPER_BASE_URL)
        response = httpx.Response(422, request=request)
        raise APIError(
            '{"code":10041000,"message":"unprocessable"}',
            http_error=httpx.HTTPStatusError("422", request=request, response=response),
        )

    monkeypatch.setattr(AlpacaService, "submit_order", raise_unprocessable)
    call_command("emit_orders")
    bp.refresh_from_db()
    assert bp.order_status == "REJECTED"
    assert SystemEvent.objects.filter(message__icontains="RECHAZADA").exists()


# --- sync_alpaca ----------------------------------------------------------------


def _seed_broker_state(
    fake: FakeTradingClient,
    order_id: uuid.UUID,
    status: OrderStatus,
    filled_qty: str,
    filled_avg: str | None,
    activities: list[dict],
) -> None:
    """Estados como enums reales del SDK: el fake debe reproducir la forma
    del broker, no su versión idealizada (C1 se ocultó con strings planos)."""
    fake.orders[order_id] = SimpleNamespace(
        id=order_id, status=status, filled_qty=filled_qty, filled_avg_price=filled_avg
    )
    fake.activities = activities


@PAPER_ENV
def test_sync_marks_filled_and_emits_oco_once(db, monkeypatch) -> None:
    """Fill completo → FILLED + BrokerFillEvent + OCO GTC una sola vez.
    Re-corrida del sync: cero efectos nuevos (idempotencia doble)."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)

    call_command("emit_orders")
    bp.refresh_from_db()
    entry_order_id = bp.broker_order_id
    activity_id = "20260904120000000::045b3b8d-5b45-4eba-ba46-c3a3345d8255"
    _seed_broker_state(
        fake,
        entry_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg="40.0000",
        activities=[
            {
                "id": activity_id,
                "order_id": str(entry_order_id),
                "qty": "14",
                "price": "40.00",
                "cum_qty": "14",
                "side": "buy",
                "symbol": "BRKR",
                "transaction_time": "2026-09-04T12:00:00Z",
            }
        ],
    )

    call_command("sync_alpaca")

    bp.refresh_from_db()
    assert bp.order_status == "FILLED"
    assert bp.broker_status == "filled"
    assert bp.broker_filled_qty == Decimal("14.0000")
    assert bp.broker_filled_avg_price == Decimal("40.0000")
    assert bp.last_synced_at is not None
    # OCO: GTC, con las piernas TP/SL congeladas de la póliza.
    assert bp.broker_oco_order_id is not None
    oco_req = fake.submitted[1]
    assert oco_req.order_class.value == "oco"
    assert oco_req.time_in_force.value == "gtc"
    assert oco_req.take_profit.limit_price == 43.3
    assert oco_req.stop_loss.stop_price == 37.8
    assert oco_req.qty == 14
    assert oco_req.client_order_id == str(client_order_id(bp.pk, ":oco"))
    # Fill registrado una sola vez + eventos.
    assert BrokerFillEvent.objects.filter(blueprint=bp).count() == 1
    fill = BrokerFillEvent.objects.get(blueprint=bp)
    assert fill.qty == Decimal("14")
    assert fill.price == Decimal("40.00")
    assert SystemEvent.objects.filter(message__icontains="FILL").exists()
    assert SystemEvent.objects.filter(message__icontains="OCO GTC").exists()

    # Re-corrida: nada nuevo (ni fill, ni OCO, ni eventos).
    call_command("sync_alpaca")
    assert len(fake.submitted) == 2  # solo entrada + OCO original
    assert BrokerFillEvent.objects.count() == 1
    assert SystemEvent.objects.filter(message__icontains="OCO GTC").count() == 1


@PAPER_ENV
def test_sync_records_cancelled_terminal(db, monkeypatch) -> None:
    """canceled del broker → CANCELLED + epitafio; sin OCO (nada que proteger)."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    _seed_broker_state(
        fake,
        bp.broker_order_id,
        status=OrderStatus.CANCELED,
        filled_qty="0",
        filled_avg=None,
        activities=[],
    )

    call_command("sync_alpaca")

    bp.refresh_from_db()
    assert bp.order_status == "CANCELLED"
    assert bp.broker_oco_order_id is None
    assert SystemEvent.objects.filter(message__icontains="terminó en CANCELLED").exists()


@PAPER_ENV
def test_sync_partial_fill_stays_alive(db, monkeypatch) -> None:
    """Fill parcial: cantidad/precio actualizan; la orden sigue PLACED, sin OCO."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    _seed_broker_state(
        fake,
        bp.broker_order_id,
        status=OrderStatus.PARTIALLY_FILLED,
        filled_qty="5",
        filled_avg="40.0000",
        activities=[],
    )

    call_command("sync_alpaca")

    bp.refresh_from_db()
    assert bp.order_status == "PLACED"
    assert bp.broker_status == "partially_filled"
    assert bp.broker_filled_qty == Decimal("5.0000")
    assert bp.broker_oco_order_id is None


@PAPER_ENV
def test_emit_rerun_recovers_orphan_after_crash(db, monkeypatch) -> None:
    """Emit crasheado post-submit (póliza sin trazabilidad, orden viva en el
    broker): la re-corrida de emit recupera el enlace SIN duplicar la orden
    (Alpaca dedup por client_order_id) y el sync termina en FILLED legal."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    entry_order_id = bp.broker_order_id
    # Simular el crash: la fila pierde la trazabilidad del emit.
    TradeBlueprint.objects.filter(pk=bp.pk).update(
        broker_order_id=None, client_order_id=None, order_status=None
    )
    _seed_broker_state(
        fake,
        entry_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg="40.0000",
        activities=[],
    )

    call_command("emit_orders")  # recuperación: mismo client_order_id → misma orden
    bp.refresh_from_db()
    assert bp.broker_order_id == entry_order_id
    assert bp.order_status == "PLACED"
    assert len(fake.responses) == 1  # jamás hubo segunda orden en el broker

    call_command("sync_alpaca")
    bp.refresh_from_db()
    assert bp.order_status == "FILLED"  # PLACED→FILLED, sin ValidationError


# --- doctrina TIF del engine (RFC aprobado: reposo GTC, inmediata DAY) ---------


def test_engine_freezes_gtc_for_resting(db) -> None:
    """Reapertura Táctica: TODA póliza nueva nace en reposo — el GTC congela
    la intención (espera el dip sin morir al cierre). Un RESTING en DAY
    expiraría cada sesión y moriría CANCELLED sin haber esperado — prohibido.
    El DAY de entrada murió con el GENERATED (comprar a mercado)."""
    from apps.tactics.services.blueprint import generate_blueprint

    make_company("TSMD")
    make_prices("TSMD", 42.51)
    make_anchor("TSMD", 50.0)
    resting = generate_blueprint(make_verdict("TSMD", "SPECULATIVE_BUY"))
    assert resting is not None
    assert resting.status == TradeBlueprint.Status.RESTING
    assert resting.entry_tif == "GTC"
    assert resting.oco_spec["entry_leg"]["tif"] == "GTC"

    make_company("CHWD")
    make_prices("CHWD", 50.0)
    make_anchor("CHWD", 70.0)
    cheap = generate_blueprint(make_verdict("CHWD", "BUY"))
    assert cheap is not None
    assert cheap.status == TradeBlueprint.Status.RESTING  # margen grande no compra a mercado
    assert cheap.entry_tif == "GTC"


# --- guard D2: el broker dicta la verdad sobre RESTING colocadas -----------------


@pytest.mark.django_db
def test_check_resting_fills_skips_blueprints_with_broker_order(db) -> None:
    """Póliza RESTING ya emitida: el cruce local del cierre NO la voltea —
    Alpaca decide (fill real, quizá parcial, a precio real)."""
    bp = _blueprint_row()
    bp.broker_order_id = uuid.uuid4()
    bp.save(update_fields=["broker_order_id"])
    company = bp.outcome.verdict.company
    DailyPrice.objects.create(
        company=company, trade_date="2026-09-04", close=39.0
    )  # cruza el LIMIT

    stats = blueprint_svc.check_resting_fills()
    assert stats["filled"] == []
    bp.refresh_from_db()
    assert bp.status == TradeBlueprint.Status.RESTING


@pytest.mark.django_db
def test_check_resting_fills_still_flips_unplaced_resting(db) -> None:
    """Sin orden en broker, el circuito local de Fase O sigue intacto."""
    bp = _blueprint_row()
    company = bp.outcome.verdict.company
    DailyPrice.objects.create(company=company, trade_date="2026-09-04", close=39.0)

    stats = blueprint_svc.check_resting_fills()
    assert stats["count"] == 1
    bp.refresh_from_db()
    assert bp.status == TradeBlueprint.Status.GENERATED


# --- proyección de actividades ---------------------------------------------------


def test_activity_fields_projects_decimal_and_raw() -> None:
    raw = {
        "id": "act-1",
        "order_id": str(uuid.uuid4()),
        "qty": "10",
        "price": "3.27",
        "cum_qty": "10",
        "side": "buy",
        "transaction_time": "2026-09-04T12:00:00Z",
    }
    fields = activity_fields(raw)
    assert fields["qty"] == Decimal("10")
    assert fields["price"] == Decimal("3.27")
    assert str(fields["occurred_at"]) == "2026-09-04 12:00:00+00:00"
    assert fields["raw"] is raw


# --- robustez: aislamiento per-blueprint y errores transitorios -----------------


@PAPER_ENV
def test_emit_rate_limit_does_not_kill_blueprint(db, monkeypatch) -> None:
    """429 = transitorio: la póliza NO muere (order_status intacto) y el resto
    de la cola sigue emitiéndose."""
    from alpaca.common.exceptions import APIError

    victim = _blueprint_row("VCTM")
    survivor = _blueprint_row("SRVR")
    _inject_fake_client(monkeypatch)
    calls = {"n": 0}

    def flaky_submit(self, bp):
        calls["n"] += 1
        if bp.pk == victim.pk:
            request = httpx.Request("POST", PAPER_BASE_URL)
            response = httpx.Response(429, request=request)
            raise APIError(
                '{"code":42910000,"message":"rate limit"}',
                http_error=httpx.HTTPStatusError("429", request=request, response=response),
            )
        return self._client.submit_order(_request_for(bp))

    monkeypatch.setattr(AlpacaService, "submit_order", flaky_submit)
    call_command("emit_orders")

    victim.refresh_from_db()
    survivor.refresh_from_db()
    assert victim.order_status is None  # transitorio: vivo para el próximo cron
    assert survivor.order_status == "PLACED"
    assert SystemEvent.objects.filter(kind="error", message__icontains="VCTM").exists()


def _request_for(bp):
    from alpaca.trading.enums import OrderSide, TimeInForce
    from alpaca.trading.requests import LimitOrderRequest

    return LimitOrderRequest(
        symbol=bp.outcome.verdict.company.ticker,
        qty=bp.shares,
        side=OrderSide.BUY,
        type="limit",
        time_in_force=TimeInForce(bp.entry_tif.lower()),
        limit_price=float(bp.limit_price),
        client_order_id=str(client_order_id(bp.pk)),
    )


@PAPER_ENV
def test_sync_one_broken_blueprint_does_not_block_the_rest(db, monkeypatch) -> None:
    """El reconcile de una póliza explota (persist de fill falla) → evento
    ERROR y las demás se reconcilian. La rota no cambia de estado (el próximo
    sync reintenta); la sana llega a FILLED con su fill registrado."""
    from apps.broker.models import BrokerFillEvent

    broken = _blueprint_row("BROK")
    healthy = _blueprint_row("HLTY", status=TradeBlueprint.Status.GENERATED)
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    broken.refresh_from_db()
    healthy.refresh_from_db()
    fake.orders[healthy.broker_order_id] = SimpleNamespace(
        id=healthy.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="41.8600",
    )
    fake.orders[broken.broker_order_id] = SimpleNamespace(
        id=broken.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    fake.activities = [
        {
            "id": "act-broken",
            "order_id": str(broken.broker_order_id),
            "qty": "14",
            "price": "40.00",
            "cum_qty": "14",
            "side": "buy",
            "transaction_time": "2026-09-04T12:00:00Z",
        },
        {
            "id": "act-healthy",
            "order_id": str(healthy.broker_order_id),
            "qty": "14",
            "price": "41.86",
            "cum_qty": "14",
            "side": "buy",
            "transaction_time": "2026-09-04T12:00:01Z",
        },
    ]

    # La actividad de la póliza rota está corrupta (sin qty): el reconcile
    # de esa póliza explota dentro de su propia transacción.
    broken_activity = next(a for a in fake.activities if a["id"] == "act-broken")
    del broken_activity["qty"]

    call_command("sync_alpaca")

    broken.refresh_from_db()
    healthy.refresh_from_db()
    assert broken.order_status == "PLACED"  # intacta, reintenta el próximo cron
    assert healthy.order_status == "FILLED"
    assert BrokerFillEvent.objects.filter(blueprint=healthy).exists()
    assert not BrokerFillEvent.objects.filter(blueprint=broken).exists()
    assert SystemEvent.objects.filter(kind="error", message__icontains="BROK").exists()


@PAPER_ENV
def test_suspended_order_stays_watched(db, monkeypatch) -> None:
    """M6: suspended NO es terminal — la póliza sigue PLACED esperando."""
    from apps.broker.alpaca_service import map_broker_status

    assert map_broker_status("suspended") == "PLACED"
    assert map_broker_status("stopped") == "PLACED"


@PAPER_ENV
def test_oco_qty_is_fractional_safe(db, monkeypatch) -> None:
    """M7: qty del OCO viaja como Decimal sin truncar fills parciales."""
    bp = _blueprint_row()
    bp.broker_filled_qty = Decimal("13.5")
    fake = _inject_fake_client(monkeypatch)

    AlpacaService().submit_oco(bp, qty=bp.broker_filled_qty)

    assert fake.submitted[0].qty == 13.5


@PAPER_ENV
def test_sync_passes_after_window_to_activities(db, monkeypatch) -> None:
    """M8: el sync acota la ventana de activities (after= 30 días)."""
    captured = {}

    def fake_activities(self, after=None):
        captured["after"] = after
        return []

    _blueprint_row()
    _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    monkeypatch.setattr(AlpacaService, "get_trade_activities", fake_activities)

    call_command("sync_alpaca")

    assert captured["after"] is not None
    delta = dj_timezone.now() - captured["after"]
    assert timedelta(days=29) < delta < timedelta(days=31)


# --- ronda 2: rollback distribuido, dedup de ledger, paginación, órdenes ausentes


@PAPER_ENV
def test_emit_cancels_orphan_order_when_blueprint_deleted(db, monkeypatch) -> None:
    """B2 (rollback distribuido): el engine borra la póliza mientras la orden
    vuela al broker → la orden se cancela y queda en el ledger. Sin esto, una
    orden sin dueño llenaría sin OCO ni registro."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)

    def delete_then_submit(self, ordered_bp):
        # el engine se cruza en mitad de la ventana submit→save
        TradeBlueprint.objects.filter(pk=ordered_bp.pk).delete()
        return self._client.submit_order(_request_for(ordered_bp))

    monkeypatch.setattr(AlpacaService, "submit_order", delete_then_submit)
    call_command("emit_orders")

    assert fake.canceled == [fake.responses[0].id]  # la orden huérfana no queda viva
    assert SystemEvent.objects.filter(
        kind="error", message__icontains="huérfana cancelada"
    ).exists()
    assert TradeBlueprint.objects.filter(pk=bp.pk).count() == 0


@PAPER_ENV
def test_isolation_error_is_deduped_across_runs(db, monkeypatch) -> None:
    """B3: la misma póliza rota en dos syncs consecutivos = UN solo evento
    ERROR (la tormenta de ledger se corta por dedup_key)."""
    broken = _blueprint_row("BROK")
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    broken.refresh_from_db()
    fake.orders[broken.broker_order_id] = SimpleNamespace(
        id=broken.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    fake.activities = [
        {
            "id": "act-broken",
            "order_id": str(broken.broker_order_id),
            # sin qty: el reconcile de esta póliza explota siempre
            "price": "40.00",
            "cum_qty": "14",
            "side": "buy",
            "transaction_time": "2026-09-04T12:00:00Z",
        }
    ]

    call_command("sync_alpaca")
    call_command("sync_alpaca")

    errors = SystemEvent.objects.filter(kind="error", message__icontains="BROK")
    assert errors.count() == 1


@PAPER_ENV
def test_batch_failure_logs_single_aggregate_event(db, monkeypatch) -> None:
    """B3: get_orders_all caído = UN evento agregado, no 106 clones."""
    bps = [_blueprint_row(f"BTCH{i}") for i in range(5)]
    _inject_fake_client(monkeypatch)
    call_command("emit_orders")

    def boom(self):
        raise RuntimeError("broker caído")

    monkeypatch.setattr(AlpacaService, "get_orders_all", boom)
    call_command("sync_alpaca")

    errors = SystemEvent.objects.filter(kind="error", message__icontains="batch")
    assert errors.count() == 1
    for bp in bps:
        bp.refresh_from_db()
        assert bp.order_status == "PLACED"  # nada cambia de estado


@PAPER_ENV
def test_order_missing_from_batch_is_visible_not_silent(db, monkeypatch) -> None:
    """B5: batch OK pero la orden del blueprint no está (purga de Alpaca) →
    evento ERROR visible; la póliza no cambia de estado."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id, status=OrderStatus.PENDING_NEW
    )
    fake.orders.pop(bp.broker_order_id)  # el broker ya no la conoce

    call_command("sync_alpaca")

    bp.refresh_from_db()
    assert bp.order_status == "PLACED"
    assert SystemEvent.objects.filter(kind="error", message__icontains="ya no existe").exists()


def test_get_orders_all_paginates() -> None:
    """B4: el batch recorre páginas llenas de 500 con cursor `until` sobre
    created_at (el SDK de órdenes no expone page_token). Protocolo: página
    corta = fin; página llena = continuar."""
    page_size = 500
    total = 1001  # 500 + 500 + 1
    ids = [uuid.uuid4() for _ in range(total)]
    stamps = [dj_timezone.now() - timedelta(seconds=i) for i in range(total)]

    class PagingClient:
        def __init__(self):
            self.calls = 0

        def get_orders(self, filter):
            self.calls += 1
            pool = [
                t
                for t in zip(ids, stamps, strict=False)
                if filter.until is None or t[1] < filter.until
            ]
            page = pool[:page_size]
            return [SimpleNamespace(id=t[0], created_at=t[1], status=OrderStatus.NEW) for t in page]

    client = PagingClient()
    with patch.object(AlpacaService, "_build_client", staticmethod(lambda: client)):
        orders = AlpacaService().get_orders_all()

    assert {o.id for o in orders} == set(ids)
    assert client.calls == 3  # 500 + 500 + 1


@PAPER_ENV
def test_unknown_open_order_is_flagged_once(db, monkeypatch) -> None:
    """F1 (red B8): orden abierta sin blueprint = huérfana → evento ERROR con
    dedup BROKER:unknown. Jamás se auto-cancela (carrera con emit en vuelo);
    las órdenes del sistema permanecen en silencio."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id, status=OrderStatus.PENDING_NEW, symbol="BRKR"
    )
    stranger_id = uuid.uuid4()
    fake.orders[stranger_id] = SimpleNamespace(
        id=stranger_id, status=OrderStatus.NEW, symbol="GHOST"
    )

    call_command("sync_alpaca")
    call_command("sync_alpaca")  # la segunda corrida NO re-alerta

    events_rows = SystemEvent.objects.filter(kind="error", message__icontains="DESCONOCIDA")
    assert events_rows.count() == 1
    assert str(stranger_id) in events_rows.get().message
    bp.refresh_from_db()
    assert bp.order_status == "PLACED"  # el escáner jamás toca estado


@PAPER_ENV
def test_terminal_unknown_orders_are_ignored(db, monkeypatch) -> None:
    """Una orden ajena ya TERMINAL (archivada por el broker) no es riesgo."""
    fake = _inject_fake_client(monkeypatch)
    fake.orders[uuid.uuid4()] = SimpleNamespace(
        id=uuid.uuid4(), status=OrderStatus.CANCELED, symbol="OLD"
    )

    call_command("sync_alpaca")

    assert not SystemEvent.objects.filter(message__icontains="DESCONOCIDA").exists()


# --- M5: el Vigía — ciclo de vida del OCO --------------------------------------


def _seed_oco_state(
    fake: FakeTradingClient, oco_id: uuid.UUID, status: OrderStatus, legs: list
) -> None:
    fake.orders[oco_id] = SimpleNamespace(
        id=oco_id,
        status=status,
        legs=legs,
        symbol="BRKR",
        filled_qty=None,
        filled_avg_price=None,
    )


def _leg(status: OrderStatus, order_type: str, price: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        status=status,
        order_type=order_type,
        filled_avg_price=price,
        filled_at=dj_timezone.now() if status == OrderStatus.FILLED else None,
        limit_price=price if order_type == "limit" else None,
        stop_price=price if order_type == "stop" else None,
    )


def _run_to_filled_oco(monkeypatch, exit_type: str, exit_price: str) -> TradeBlueprint:
    """Flujo completo: emit → sync (FILLED + OCO emitido) → OCO resuelto en
    el broker → segundo sync debe registrar la salida."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )

    call_command("sync_alpaca")
    bp.refresh_from_db()
    oco_id = bp.broker_oco_order_id
    assert oco_id is not None

    # El broker resuelve el OCO: una pierna llena, la otra cancelada
    filled_leg = _leg(OrderStatus.FILLED, exit_type, exit_price)
    other_leg = _leg(OrderStatus.CANCELED, "stop" if exit_type == "limit" else "limit", "37.8000")
    _seed_oco_state(fake, oco_id, OrderStatus.FILLED, legs=[filled_leg, other_leg])

    call_command("sync_alpaca")
    bp.refresh_from_db()
    return bp


@PAPER_ENV
def test_oco_resolves_take_profit_with_pnl(db, monkeypatch) -> None:
    """OCO llenó por la pierna TP (LIMIT): exit_kind=TP, P&L positivo, evento
    con dedup y re-corrida sin duplicado (guard oco_resolved_at + dedup_key)."""
    bp = _run_to_filled_oco(monkeypatch, exit_type="limit", exit_price="43.3000")

    assert bp.exit_kind == "TP"
    assert bp.exit_price == Decimal("43.3000")
    assert bp.oco_resolved_at is not None
    assert bp.broker_oco_status == "filled"
    events_rows = SystemEvent.objects.filter(
        dedup_key__startswith=f"BROKER:oco:{bp.broker_oco_order_id}"
    )
    assert events_rows.count() == 1
    assert "+8.25%" in events_rows.get().message  # (43.30-40.00)/40.00


@PAPER_ENV
def test_oco_resolves_stop_loss_with_pnl(db, monkeypatch) -> None:
    """OCO llenó por la pierna SL (STOP): exit_kind=SL, P&L negativo."""
    bp = _run_to_filled_oco(monkeypatch, exit_type="stop", exit_price="37.8000")

    assert bp.exit_kind == "SL"
    assert bp.exit_price == Decimal("37.8000")
    events_rows = SystemEvent.objects.filter(
        dedup_key__startswith=f"BROKER:oco:{bp.broker_oco_order_id}"
    )
    assert events_rows.count() == 1
    assert "-5.50%" in events_rows.get().message  # (37.80-40.00)/40.00


@PAPER_ENV
def test_oco_resolution_is_idempotent(db, monkeypatch) -> None:
    """Re-corrida tras la resolución: cero eventos nuevos, valores intactos."""
    bp = _run_to_filled_oco(monkeypatch, exit_type="limit", exit_price="43.3000")
    resolved_at = bp.oco_resolved_at

    call_command("sync_alpaca")
    call_command("sync_alpaca")

    bp.refresh_from_db()
    assert bp.oco_resolved_at == resolved_at
    assert (
        SystemEvent.objects.filter(
            dedup_key__startswith=f"BROKER:oco:{bp.broker_oco_order_id}"
        ).count()
        == 1
    )


@PAPER_ENV
def test_oco_still_working_only_updates_status(db, monkeypatch) -> None:
    """OCO vivo en el broker: solo trazabilidad de estado, sin resolución."""
    bp = _run_to_filled_oco(monkeypatch, exit_type="limit", exit_price="43.3000")
    # resetear: forzar un escenario working (sin resolución)
    TradeBlueprint.objects.filter(pk=bp.pk).update(
        oco_resolved_at=None, exit_kind=None, exit_price=None
    )
    fake = FakeTradingClient()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    fake.orders[bp.broker_oco_order_id] = SimpleNamespace(
        id=bp.broker_oco_order_id,
        status=OrderStatus.ACCEPTED,
        legs=[],
        symbol="BRKR",
        filled_qty=None,
        filled_avg_price=None,
    )
    monkeypatch.setattr(AlpacaService, "get_orders_all", lambda self: list(fake.orders.values()))

    call_command("sync_alpaca")

    bp.refresh_from_db()
    assert bp.broker_oco_status == "accepted"
    assert bp.oco_resolved_at is None
    assert bp.exit_kind is None


@PAPER_ENV
def test_oco_canceled_alerts_operator(db, monkeypatch) -> None:
    """OCO cancelado sin resolver = posición SIN escudo: evento ERROR con
    dedup + línea de alerta. Estado del entry intacto (FILLED)."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()
    old_oco = bp.broker_oco_order_id
    _seed_oco_state(fake, old_oco, OrderStatus.CANCELED, legs=[])
    fake.orders[old_oco] = SimpleNamespace(
        id=old_oco, status=OrderStatus.CANCELED, filled_qty=None, filled_avg_price=None
    )

    call_command("sync_alpaca")

    bp.refresh_from_db()
    # L4-2 (decreto): el Vigía delata Y cura en el mismo pase
    assert bp.order_status == "FILLED"  # el entry no se re-escribe
    assert SystemEvent.objects.filter(kind="error", message__icontains="SIN escudo").exists()
    assert bp.broker_oco_order_id != old_oco  # re-escudo con cid versionado
    new_oco = bp.broker_oco_order_id
    assert SystemEvent.objects.filter(dedup_key__startswith=f"RESHIELD:{new_oco}").exists()


# --- F76-bis: salida sin piernas (auditoría de producción DV/EVR) ------------


def _run_to_open_oco(monkeypatch) -> tuple[TradeBlueprint, FakeTradingClient]:
    """emit → sync (FILLED + OCO emitido) y PARAR: el test siembra el estado
    terminal del broker que quiera ensayar."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()
    assert bp.broker_oco_order_id is not None
    return bp, fake


def _sell_fill(oco_id: uuid.UUID, price: str, *, qty: str = "14") -> dict:
    # Fecha RELATIVA: el sync filtra por ACTIVITIES_WINDOW_DAYS (30d). Una
    # fecha hardcodeada (2026-09-14) salió de la ventana el 14-oct y el test
    # se pudría con el calendario — mismo mecanismo del bug que reproduce.
    from django.utils import timezone as dj_tz

    recent = (dj_tz.now() - timedelta(days=1)).isoformat()
    return {
        "id": f"fill-{oco_id}",
        "activity_type": "FILL",
        "symbol": "BRKR",
        "side": "sell",
        "qty": qty,
        "price": price,
        "cum_qty": qty,
        "order_id": str(oco_id),
        "transaction_time": recent,
        "order_status": "filled",
    }


@PAPER_ENV
def test_oco_tp_filled_without_legs_resolves_from_sell_fill(db, monkeypatch) -> None:
    """Bug 3 (DV): el parent llenó y nested NO trae piernas — la salida se
    resuelve con el último fill vendedor. Position CLOSED, sin re-escudo."""
    bp, fake = _run_to_open_oco(monkeypatch)
    _seed_oco_state(fake, bp.broker_oco_order_id, OrderStatus.FILLED, legs=[])
    fake.orders[bp.broker_oco_order_id].filled_avg_price = None
    fake.activities = [_sell_fill(bp.broker_oco_order_id, "43.30")]
    fake.positions = []  # la posición ya no existe en el broker

    call_command("sync_alpaca")
    bp.refresh_from_db()

    assert bp.exit_kind == "TP"  # 43.30 >= tp congelado 43.30
    assert bp.exit_price == Decimal("43.30")
    assert bp.oco_resolved_at is not None
    assert SystemEvent.objects.filter(
        dedup_key=f"BROKER:oco:{bp.broker_oco_order_id}",
        message__icontains="SALIDA TP",
    ).exists()
    assert bp.position.status == Position.Status.CLOSED
    # idempotente: la re-corrida no duplica la salida
    call_command("sync_alpaca")
    assert SystemEvent.objects.filter(dedup_key=f"BROKER:oco:{bp.broker_oco_order_id}").count() == 1


@PAPER_ENV
def test_oco_sl_canceled_parent_resolves_from_sell_fill(db, monkeypatch) -> None:
    """Bug 1 (EVR y 8 hermanas): el SL llenó, la pata limit GUARDADA quedó
    canceled — la salida se resuelve en vez de re-escudar sobre el cadáver."""
    bp, fake = _run_to_open_oco(monkeypatch)
    old_oco = bp.broker_oco_order_id
    _seed_oco_state(fake, old_oco, OrderStatus.CANCELED, legs=[])
    fake.activities = [_sell_fill(old_oco, "37.80")]
    fake.positions = []  # EVR ya no existe en el broker

    call_command("sync_alpaca")
    bp.refresh_from_db()

    assert bp.exit_kind == "SL"  # 37.80 < tp congelado
    assert bp.exit_price == Decimal("37.80")
    assert bp.oco_resolved_at is not None
    assert bp.position.status == Position.Status.CLOSED
    assert SystemEvent.objects.filter(message__icontains="SALIDA SL").exists()
    # jamás re-escudo sobre acciones ya vendidas
    assert SystemEvent.objects.filter(message__icontains="SIN escudo").count() == 0


@PAPER_ENV
def test_oco_canceled_with_live_position_re_shields(db, monkeypatch) -> None:
    """OCO terminal con la posición AÚN VIVA = escudo muerto de verdad:
    re-escudo (L4-2), jamás salida fabricada con el fill de otro lote."""
    bp, fake = _run_to_open_oco(monkeypatch)
    old_oco = bp.broker_oco_order_id
    _seed_oco_state(fake, old_oco, OrderStatus.CANCELED, legs=[])
    fake.activities = [_sell_fill(old_oco, "37.80")]  # fill ajeno (otro lote)
    fake.positions = [
        SimpleNamespace(
            symbol="BRKR",
            qty="14",
            avg_entry_price="40.00",
            current_price="39.00",
            unrealized_pl="-14.00",
            unrealized_plpc="-0.025",
            market_value="546.00",
            cost_basis="560.00",
        )
    ]

    call_command("sync_alpaca")
    bp.refresh_from_db()

    assert bp.exit_kind is None  # la posición sigue viva: no hay salida
    assert bp.oco_resolved_at is None
    assert SystemEvent.objects.filter(message__icontains="SIN escudo").exists()
    assert bp.broker_oco_order_id != old_oco  # re-escudo legítimo


@PAPER_ENV
def test_oco_canceled_position_gone_without_sell_fill_keeps_error_path(db, monkeypatch) -> None:
    """Posición desaparecida pero sin fill vendedor conocido: sin precio no
    hay salida honesta — el camino antiguo (delatar + re-escudo) manda."""
    bp, fake = _run_to_open_oco(monkeypatch)
    old_oco = bp.broker_oco_order_id
    _seed_oco_state(fake, old_oco, OrderStatus.CANCELED, legs=[])
    fake.activities = []
    fake.positions = []

    call_command("sync_alpaca")
    bp.refresh_from_db()

    assert bp.exit_kind is None
    assert SystemEvent.objects.filter(kind="error", message__icontains="SIN escudo").exists()


@PAPER_ENV
def test_positions_fetch_failure_degrades_to_re_shield(db, monkeypatch) -> None:
    """get_positions caído: sin verdad de posición no se fingen salidas —
    degradación al comportamiento anterior (re-escudo) con error agregado."""
    bp, fake = _run_to_open_oco(monkeypatch)
    old_oco = bp.broker_oco_order_id
    _seed_oco_state(fake, old_oco, OrderStatus.CANCELED, legs=[])
    fake.activities = [_sell_fill(old_oco, "37.80")]
    monkeypatch.setattr(
        AlpacaService, "get_positions", lambda self: (_ for _ in ()).throw(RuntimeError("caído"))
    )

    call_command("sync_alpaca")
    bp.refresh_from_db()

    assert bp.exit_kind is None
    assert SystemEvent.objects.filter(message__icontains="get_positions").exists()
    assert SystemEvent.objects.filter(message__icontains="SIN escudo").exists()


@PAPER_ENV
def test_vigia_telegram_only_when_executions(db, monkeypatch) -> None:
    """Q2/ruido cero: el Telegram del Vigía sale SOLO con ejecuciones;
    una corrida muda no toca la red de notificación."""
    sent: list[str] = []
    _blueprint_row()
    _inject_fake_client(monkeypatch)

    def capture(text: str) -> bool:
        sent.append(text)
        return True

    # 1) corrida sin eventos (póliza no llena): silencio absoluto
    call_command("emit_orders")
    call_command("sync_alpaca")
    assert sent == []

    # 2) corrida con fill: resumen del Vigía
    bp = TradeBlueprint.objects.first()
    assert bp is not None
    assert bp.broker_order_id is not None
    fake2 = FakeTradingClient()
    fake2.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    monkeypatch.setattr(AlpacaService, "get_orders_all", lambda self: list(fake2.orders.values()))
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", capture)

    call_command("sync_alpaca")

    assert len(sent) == 1
    assert "VIGÍA ALPACA" in sent[0]
    assert "FILL" in sent[0]


# --- endpoint /api/v1/broker/sync (n8n Workflow 11) -----------------------------


@PAPER_ENV
def test_broker_sync_endpoint_returns_stats(db, monkeypatch) -> None:
    """El endpoint comparte run_sync con el CLI (Q2): 200 + stats JSON."""
    from django.test import Client

    _blueprint_row()
    _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp = TradeBlueprint.objects.first()
    assert bp is not None
    assert bp.broker_order_id is not None
    fake = FakeTradingClient()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    monkeypatch.setattr(AlpacaService, "get_orders_all", lambda self: list(fake.orders.values()))

    response = Client().post("/api/v1/broker/sync")

    assert response.status_code == 200
    body = response.json()
    assert body["filled"] == 1
    bp.refresh_from_db()
    assert bp.order_status == "FILLED"


@PAPER_ENV
def test_broker_sync_endpoint_fails_loud_on_crash(db, monkeypatch) -> None:
    """Crash de run_sync → 500 (el errorWorkflow de n8n dispara el Telegram).
    Nota: los fallos de red del batch se aíslan DENTRO de run_sync (200 con
    evento ERROR) — solo un crash no aislado llega aquí."""

    def boom(service=None):
        raise RuntimeError("kill-switch activado a mitad de vuelo")

    monkeypatch.setattr("apps.broker.services.sync.run_sync", boom)

    response = Client().post("/api/v1/broker/sync")

    assert response.status_code == 500


@PAPER_ENV
def test_fractional_fill_is_flagged_naked_and_idempotent(db, monkeypatch) -> None:
    """F4-2: fill fraccional (<1 acción) sin OCO posible = posición desnuda →
    evento ERROR con dedup (visible pero sin inundar el ledger) + alerta.
    Idempotente: dos corridas, un solo evento."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    assert bp.broker_order_id is not None
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="0.5",
        filled_avg_price="40.0000",
    )

    call_command("sync_alpaca")
    call_command("sync_alpaca")

    bp.refresh_from_db()
    assert bp.order_status == "FILLED"
    assert bp.broker_oco_order_id is None  # jamás se emite OCO fraccional
    errors = SystemEvent.objects.filter(kind="error", message__icontains="fraccional")
    assert errors.count() == 1
    assert "DESNUDA" in errors.get().message or "desnuda" in errors.get().message


# --- cartera espejo (A.2+): read-only por decreto ------------------------------


def _position(
    symbol: str,
    qty: str,
    avg: str,
    price: str,
    pl: str,
    plpc: str | None = None,
    mv: str | None = None,
    basis: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        symbol=symbol,
        qty=qty,
        avg_entry_price=avg,
        current_price=price,
        unrealized_pl=pl,
        unrealized_plpc=plpc,
        market_value=mv,
        cost_basis=basis,
    )


def _write_queries(queries: list) -> list[str]:
    """SQL de escritura (primera palabra): la inmutabilidad absoluta se
    demuestra con el log de la conexión, no con confianza."""
    return [
        q["sql"] for q in queries if q["sql"].lstrip()[:6].upper() in {"INSERT", "UPDATE", "DELETE"}
    ]


@PAPER_ENV
def test_mirror_reconciles_grouped_blueprints_zero_writes(db, monkeypatch) -> None:
    """HRMY 35+35 (dos pólizas FILLED) → 70 contra posición Alpaca de 70:
    match. Posición sin blueprint (compra manual) → 'unknown'. Cero
    consultas de escritura: el espejo cruza en memoria, jamás persiste."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.broker.services.mirror import run_mirror

    bp1 = _blueprint_row(ticker="HRMY")
    bp2 = _blueprint_row(
        company=bp1.outcome.verdict.company
    )  # ticker único: misma company, dos pólizas
    TradeBlueprint.objects.filter(pk=bp1.pk).update(
        order_status="FILLED",
        broker_filled_qty=Decimal("35"),
        broker_filled_avg_price=Decimal("41.7900"),
        broker_oco_order_id=uuid.uuid4(),
        broker_oco_status="new",
    )
    TradeBlueprint.objects.filter(pk=bp2.pk).update(
        order_status="FILLED",
        broker_filled_qty=Decimal("35"),
        broker_filled_avg_price=Decimal("41.7100"),
    )
    fake = _inject_fake_client(monkeypatch)
    fake.positions = [
        _position("HRMY", "70", "41.75", "41.83", "5.60", "8", "2928.10", "2922.50"),
        _position("SMPL", "263", "11.29", "11.35", "14.47", "4.9", "2985.05", "2969.27"),
    ]

    with CaptureQueriesContext(connection) as ctx:
        data = run_mirror()

    assert not _write_queries(ctx.captured_queries)
    rows = {r["ticker"]: r for r in data["positions"]}
    hrmy = rows["HRMY"]
    assert hrmy["blueprint_qty"] == Decimal("70.0000")
    assert hrmy["alpaca_qty"] == Decimal("70")
    assert hrmy["match"] is True
    assert hrmy["avg_entry_price"] == Decimal("41.75")
    assert len(hrmy["ocos"]) == 1
    assert hrmy["unrealized_plpc"] == Decimal("8")
    assert hrmy["market_value"] == Decimal("2928.10")
    assert hrmy["cost_basis"] == Decimal("2922.50")
    assert [u["symbol"] for u in data["unknown"]] == ["SMPL"]
    assert data["mismatched"] == []
    assert data["total"] == 2


@PAPER_ENV
def test_mirror_flags_blueprint_without_position(db, monkeypatch) -> None:
    """Blueprint FILLED sin posición real (OCO ejecutado aún sin resolver o
    venta manual): se exhibe como anomalía, jamás se corrige."""
    from apps.broker.services.mirror import run_mirror

    bp = _blueprint_row(ticker="DT")
    TradeBlueprint.objects.filter(pk=bp.pk).update(
        order_status="FILLED", broker_filled_qty=Decimal("56")
    )
    fake = _inject_fake_client(monkeypatch)
    fake.positions = []

    data = run_mirror()

    assert [m["ticker"] for m in data["mismatched"]] == ["DT"]
    assert data["total"] == 0


@PAPER_ENV
def test_mirror_endpoint_read_only_and_fail_loud(db, monkeypatch) -> None:
    """GET /broker/positions: espejo 200 sin una sola escritura; crash del
    servicio → 500 fail-loud (patrón _fail de la casa)."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    fake = _inject_fake_client(monkeypatch)
    fake.positions = [_position("SMPL", "263", "11.29", "11.35", "14.47")]

    with CaptureQueriesContext(connection) as ctx:
        response = Client().get("/api/v1/broker/positions")
    assert response.status_code == 200
    assert not _write_queries(ctx.captured_queries)
    body = response.json()
    assert body["total"] == 1
    assert body["unknown"][0]["symbol"] == "SMPL"

    with patch("apps.broker.services.mirror.run_mirror", side_effect=RuntimeError("broker caído")):
        response = Client().get("/api/v1/broker/positions")
    assert response.status_code == 500


# --- dashboard PANORAMA: espejo Alpaca embebido --------------------------------


def _admin_client() -> Client:
    from django.contrib.auth.models import User

    admin = User.objects.create_superuser("op", "op@x.com", "pw")
    client = Client()
    client.force_login(admin)
    return client


@PAPER_ENV
def test_dashboard_shows_alpaca_mirror(db, monkeypatch) -> None:
    """El espejo read-only entra al PANORAMA: las operaciones del sistema
    visibles aunque la cartera manual (Position) esté vacía."""
    fake = _inject_fake_client(monkeypatch)
    fake.positions = [
        _position("HRMY", "70", "41.75", "41.98", "16.10", "22.7", "2938.60", "2922.50"),
        _position("SMPL", "263", "11.29", "11.31", "5.26", "1.8", "2974.53", "2969.27"),
    ]

    response = _admin_client().get("/admin/dashboard/")

    assert response.status_code == 200
    html = response.content.decode()
    assert "BROKER // ALPACA" in html
    assert "HRMY" in html
    assert "SMPL" in html
    assert "BROKER // DISTRIBUCIÓN" in html
    assert "BROKER // P/L LATENTE" in html


@PAPER_ENV
def test_dashboard_survives_broker_crash(db, monkeypatch) -> None:
    """Broker caído: el PANORAMA no muere — panel de espejo indisponible,
    el resto del dashboard opera con datos locales."""
    from apps.broker.services import mirror

    def boom() -> None:
        raise RuntimeError("broker caído")

    monkeypatch.setattr(mirror, "run_mirror", boom)

    response = _admin_client().get("/admin/dashboard/")

    assert response.status_code == 200
    html = response.content.decode()
    assert "ESPEJO INDISPONIBLE" in html
    assert "HRMY" not in html
    assert "BROKER // DISTRIBUCIÓN" not in html


# --- Fase B.1: oráculo de capital + centinela (heartbeat) ----------------------


def _account(
    equity: str | None = "100014.53",
    cash: str | None = "85000.00",
    bp: str | None = "185000.00",
    last: str | None = "99950.00",
) -> SimpleNamespace:
    return SimpleNamespace(equity=equity, cash=cash, buying_power=bp, last_equity=last)


@PAPER_ENV
def test_get_account_projects_decimals(db, monkeypatch) -> None:
    """El oráculo de capital proyecta Decimal estrictos — jamás float."""
    fake = _inject_fake_client(monkeypatch)
    fake.account = _account()
    data = AlpacaService().get_account()
    assert data["equity"] == Decimal("100014.53")
    assert data["cash"] == Decimal("85000.00")
    assert data["buying_power"] == Decimal("185000.00")
    assert data["last_equity"] == Decimal("99950.00")


@PAPER_ENV
def test_get_account_rejects_dict_variant(db, monkeypatch) -> None:
    """La variante anotada dict del SDK jamás pasa: BrokerProtocolError."""
    fake = _inject_fake_client(monkeypatch)
    fake.account = {"equity": "1"}
    with pytest.raises(BrokerProtocolError):
        AlpacaService().get_account()


@PAPER_ENV
def test_run_heartbeat_green_and_zero_writes(db, monkeypatch) -> None:
    """Latido verde: conteos exactos, 🟢 capturado y CERO escrituras — el
    centinela es observador puro (el historial de n8n es su registro)."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.broker.models import BrokerFillEvent
    from apps.broker.services.heartbeat import run_heartbeat

    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    fake.account = _account()
    call_command("emit_orders")
    bp.refresh_from_db()
    TradeBlueprint.objects.filter(pk=bp.pk).update(
        order_status="FILLED",
        broker_filled_qty=Decimal("14"),
        broker_filled_avg_price=Decimal("40.0000"),
        broker_oco_order_id=uuid.uuid4(),
        broker_oco_status="new",
    )
    BrokerFillEvent.objects.create(
        blueprint=bp,
        alpaca_activity_id="20260905::test-fill",
        order_id=uuid.uuid4(),
        side="buy",
        qty=Decimal("14"),
        price=Decimal("40.0000"),
        cum_qty=Decimal("14"),
        occurred_at=dj_timezone.now(),
    )
    sent: list[str] = []
    monkeypatch.setattr(
        "apps.core.services.alerts.send_telegram_alert", lambda text: sent.append(text)
    )

    with CaptureQueriesContext(connection) as ctx:
        stats = run_heartbeat()

    assert not _write_queries(ctx.captured_queries)
    assert stats["live_policies"] == 1
    assert stats["filled_open"] == 1
    assert stats["ocos_alive"] == 1
    assert stats["fills_today"] == 1
    assert stats["equity"] == Decimal("100014.53")
    assert stats["buying_power"] == Decimal("185000.00")
    assert len(sent) == 1
    assert "🟢 SISTEMA OPERATIVO" in sent[0]
    assert "1 pólizas vivas" in sent[0]


@PAPER_ENV
def test_run_heartbeat_alpaca_down_propagates(db, monkeypatch) -> None:
    """Broker ilegible: el latido falla en voz alta (endpoint → 500 →
    errorWorkflow de n8n → Telegram de crash). Doble cobertura del silencio."""
    from apps.broker.services.heartbeat import run_heartbeat

    fake = _inject_fake_client(monkeypatch)
    closed: list[int] = []
    fake._session = SimpleNamespace(close=lambda: closed.append(1))
    monkeypatch.setattr(
        AlpacaService,
        "get_account",
        lambda self: (_ for _ in ()).throw(BrokerProtocolError("cuenta ilegible")),
    )
    with pytest.raises(BrokerProtocolError):
        run_heartbeat()
    assert closed == [1]  # el finally libera la sesión incluso al morir


@PAPER_ENV
def test_heartbeat_endpoint_200_and_fail_loud(db, monkeypatch) -> None:
    """POST /broker/heartbeat: 200 con stats; crash → 500 (patrón _fail)."""
    fake = _inject_fake_client(monkeypatch)
    fake.account = _account()
    response = Client().post("/api/v1/broker/heartbeat")
    assert response.status_code == 200
    assert response.json()["live_policies"] == 0
    assert response.json()["equity"] == "100014.53"

    with patch(
        "apps.broker.services.heartbeat.run_heartbeat",
        side_effect=RuntimeError("catástrofe"),
    ):
        response = Client().post("/api/v1/broker/heartbeat")
    assert response.status_code == 500


@PAPER_ENV
def test_dashboard_shows_account_treasury(db, monkeypatch) -> None:
    """El Tesoro Real entra al espejo: EQUITY/BP visibles en la meta."""
    fake = _inject_fake_client(monkeypatch)
    fake.account = _account()
    fake.positions = [
        _position("HRMY", "70", "41.75", "41.98", "16.10", "22.7", "2938.60", "2922.50"),
    ]
    html = _admin_client().get("/admin/dashboard/").content.decode()
    assert "EQUITY" in html
    assert "BP" in html


@PAPER_ENV
def test_dashboard_without_account_still_200(db, monkeypatch) -> None:
    """Broker ilegible: el PANORAMA degrada sin la línea de cuenta (200)."""
    _inject_fake_client(monkeypatch)
    monkeypatch.setattr(
        AlpacaService,
        "get_account",
        lambda self: (_ for _ in ()).throw(BrokerProtocolError("cuenta ilegible")),
    )
    response = _admin_client().get("/admin/dashboard/")
    assert response.status_code == 200
    assert "EQUITY" not in response.content.decode()


# --- Hardening B.1 (V3+V5): el sistema ante el abismo --------------------------


@PAPER_ENV
def test_get_account_missing_fields_raise_named(db, monkeypatch) -> None:
    """Campos Optional[str] de la API con None/vacío → error de dominio con
    el campo nombrado, jamás un InvalidOperation crudo."""
    fake = _inject_fake_client(monkeypatch)
    fake.account = _account(equity=None)
    with pytest.raises(BrokerProtocolError, match="equity"):
        AlpacaService().get_account()
    fake.account = _account(bp="")
    with pytest.raises(BrokerProtocolError, match="buying_power"):
        AlpacaService().get_account()


@PAPER_ENV
def test_get_account_rejects_non_finite(db, monkeypatch) -> None:
    """nan/inf/1e999 parsean como Decimal válido: envenenan aritmética
    futura (B.3). La frontera los rechaza explícitamente."""
    fake = _inject_fake_client(monkeypatch)
    fake.account = _account(bp="nan")
    with pytest.raises(BrokerProtocolError, match="buying_power"):
        AlpacaService().get_account()
    fake.account = _account(cash="inf")
    with pytest.raises(BrokerProtocolError, match="cash"):
        AlpacaService().get_account()


@PAPER_ENV
def test_run_heartbeat_timeout_propagates_and_500(db, monkeypatch) -> None:
    """Timeout absoluto de Alpaca: el latido muere en voz alta (jamás un 🟢
    falso) y el endpoint responde 500 → errorWorkflow → Telegram."""
    import httpx

    from apps.broker.services.heartbeat import run_heartbeat

    _inject_fake_client(monkeypatch)
    monkeypatch.setattr(
        AlpacaService,
        "get_account",
        lambda self: (_ for _ in ()).throw(httpx.ReadTimeout("tiempo agotado /v2/account")),
    )
    with pytest.raises(httpx.ReadTimeout):
        run_heartbeat()
    with patch(
        "apps.broker.services.heartbeat.run_heartbeat",
        side_effect=httpx.ReadTimeout("timeout"),
    ):
        response = Client().post("/api/v1/broker/heartbeat")
    assert response.status_code == 500


@PAPER_ENV
def test_run_heartbeat_db_locked_propagates_and_500(db, monkeypatch) -> None:
    """Base de datos bloqueada: propagación cruda (el centinela no silencia
    entropía) y 500 del endpoint — doble cobertura intacta."""
    from django.db import OperationalError

    from apps.broker.services import heartbeat
    from apps.broker.services.heartbeat import run_heartbeat

    fake = _inject_fake_client(monkeypatch)
    fake.account = _account()

    class Locked:
        def filter(self, *args, **kwargs):
            raise OperationalError("base de datos bloqueada")

    monkeypatch.setattr(heartbeat, "TradeBlueprint", SimpleNamespace(objects=Locked()))
    with pytest.raises(OperationalError):
        run_heartbeat()
    with patch(
        "apps.broker.services.heartbeat.run_heartbeat",
        side_effect=OperationalError("lock"),
    ):
        response = Client().post("/api/v1/broker/heartbeat")
    assert response.status_code == 500


# --- Hardening L2: higiene de I/O y snapshot único -----------------------------


@PAPER_ENV
def test_service_close_closes_session_idempotent(db, monkeypatch) -> None:
    """close() cierra la _session del cliente una sola vez; el fake sin
    _session es no-op (el seam de tests permanece intacto)."""
    fake = _inject_fake_client(monkeypatch)
    closed: list[int] = []
    fake._session = SimpleNamespace(close=lambda: closed.append(1))
    svc = AlpacaService()
    svc.close()
    assert closed == [1]
    svc.close()
    assert closed == [1, 1]  # Session.close() ya es idempotente: repetir es inofensivo


@PAPER_ENV
def test_run_sync_closes_service_session(db, monkeypatch) -> None:
    """El Vigía libera la sesión del broker aunque el sync crashee."""
    fake = _inject_fake_client(monkeypatch)
    closed: list[int] = []
    fake._session = SimpleNamespace(close=lambda: closed.append(1))

    call_command("sync_alpaca")
    assert closed == [1]

    with (
        patch("apps.broker.services.sync._reconcile", side_effect=RuntimeError("caos")),
        pytest.raises(RuntimeError),
    ):
        call_command("sync_alpaca")
    assert closed == [1, 1]  # cerró incluso con la corrida muerta


# --- Fase B.2: Conciencia de Cartera (el lote nace y muere con el escudo) ------


def _positions_count() -> int:
    from apps.portfolio.models import Position

    return Position.objects.count()


@PAPER_ENV
def test_sync_assimilates_position_on_oco_emit(db, monkeypatch) -> None:
    """Fill + OCO emitido → Position ACTIVE nace con qty/precio reales y
    FK enlazada. Re-corrida del Vigía: jamás un segundo lote."""
    from apps.portfolio.models import Position

    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )

    call_command("sync_alpaca")
    call_command("sync_alpaca")

    bp.refresh_from_db()
    assert _positions_count() == 1
    pos = Position.objects.get()
    assert bp.position_id == pos.id  # ty: ignore[unresolved-attribute]
    assert pos.status == "ACTIVE"
    assert pos.company == bp.outcome.verdict.company
    assert pos.shares == Decimal("14.0000")
    assert pos.average_buy_price == Decimal("40.0000")


@PAPER_ENV
def test_sync_backfills_position_for_legacy_filled(db, monkeypatch) -> None:
    """FILL heredado (OCO ya vivo, sin lote — entorno paper): la asimilación
    retroactiva nace su Position en la primera corrida del Vigía."""
    from apps.portfolio.models import Position

    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()
    # legado: se anula el lote como si nunca hubiera existido
    Position.objects.all().delete()
    bp.position = None
    bp.save(update_fields=["position"])

    call_command("sync_alpaca")

    bp.refresh_from_db()
    assert _positions_count() == 1
    assert bp.position is not None


@PAPER_ENV
def test_two_blueprints_same_ticker_two_lots(db, monkeypatch) -> None:
    """DCA por diseño: dos pólizas HRMY = dos lotes independientes."""
    from apps.portfolio.models import Position

    bp1 = _blueprint_row(ticker="HRMY")
    bp2 = _blueprint_row(company=bp1.outcome.verdict.company)
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    for bp in (bp1, bp2):
        bp.refresh_from_db()
        fake.orders[bp.broker_order_id] = SimpleNamespace(
            id=bp.broker_order_id,
            status=OrderStatus.FILLED,
            filled_qty="35",
            filled_avg_price="41.7500",
        )

    call_command("sync_alpaca")

    assert _positions_count() == 2
    assert Position.objects.filter(company__ticker="HRMY").count() == 2


@PAPER_ENV
def test_oco_exit_closes_position_and_liberates_heat(db, monkeypatch) -> None:
    """Salida TP → lote CLOSED + el heat deja de contar su riesgo (decreto
    DRY: el blueprint conoce su liberación vía oco_resolved_at)."""
    from apps.portfolio.models import Position
    from apps.tactics.services.blueprint import heat_used

    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()
    # ronda 5 (B4-3): el heat cuenta el riesgo REAL sin importar la táctica
    # (RESTING llenada por el broker ya consume cap desde el primer sync)
    heat_open = heat_used()
    assert heat_open == Decimal("30.80")  # 14 acciones x 2.20 de distancia

    filled_leg = _leg(OrderStatus.FILLED, "limit", "43.3000")
    other_leg = _leg(OrderStatus.CANCELED, "stop", "37.8000")
    _seed_oco_state(fake, bp.broker_oco_order_id, OrderStatus.FILLED, legs=[filled_leg, other_leg])

    call_command("sync_alpaca")

    bp.refresh_from_db()
    pos = Position.objects.get()
    assert pos.status == "CLOSED"
    assert bp.oco_resolved_at is not None
    assert heat_used() == Decimal("0.00")  # riesgo liberado al cerrar el lote
    assert heat_open > heat_used()


@PAPER_ENV
def test_fractional_fill_assimilates_nothing(db, monkeypatch) -> None:
    """F4-2 coherente con B.2: fill fraccional DESNUDO delata pero jamás
    asimila lote — el operador decide su destino."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="0.5",
        filled_avg_price="40.0000",
    )

    call_command("sync_alpaca")

    assert _positions_count() == 0
    assert SystemEvent.objects.filter(kind="error", message__icontains="fraccional").exists()


@PAPER_ENV
def test_migration_0006_position_is_reversible(db) -> None:
    """La migración reversible: down a 0005 y de vuelta a 0006 sin pérdida."""
    from django.core.management import call_command

    call_command("migrate", "tactics", "0005", verbosity=0)
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='tactics_tradeblueprint' AND column_name='position_id'"
        )
        assert cursor.fetchone() is None  # la FK murió con el down
    call_command("migrate", "tactics", "0006", verbosity=0)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='tactics_tradeblueprint' AND column_name='position_id'"
        )
        assert cursor.fetchone() is not None  # y resucitó


@PAPER_ENV
def test_run_sync_never_closes_injected_service(db, monkeypatch) -> None:
    """L2-A1: el servicio inyectado es del caller — el wrapper jamás cierra
    la sesión ajena (el dashboard la reutiliza para la cuenta)."""
    fake = _inject_fake_client(monkeypatch)
    closed: list[int] = []
    fake._session = SimpleNamespace(close=lambda: closed.append(1))
    svc = AlpacaService()

    from apps.broker.services.sync import run_sync

    run_sync(service=svc)
    assert closed == []

    svc.close()  # el caller cierra cuando quiere
    assert closed == [1]


@PAPER_ENV
def test_run_mirror_never_closes_injected_service(db, monkeypatch) -> None:
    fake = _inject_fake_client(monkeypatch)
    closed: list[int] = []
    fake._session = SimpleNamespace(close=lambda: closed.append(1))
    svc = AlpacaService()

    from apps.broker.services.mirror import run_mirror

    run_mirror(service=svc)
    assert closed == []


@PAPER_ENV
def test_heat_counts_filled_from_resting(db, monkeypatch) -> None:
    """B4-3: la póliza RESTING que el broker llena ANTES del chequeo diario
    ya consume cap desde el primer sync — la ventana ciega muere."""
    from apps.tactics.services.blueprint import heat_used

    bp = _blueprint_row()  # táctica RESTING (el flujo natural antes del flip)
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )

    call_command("sync_alpaca")

    bp.refresh_from_db()
    assert bp.status == "RESTING"  # táctica intacta (el chequeo diario la moverá)
    assert heat_used() == Decimal("30.80")  # el riesgo REAL ya cuenta


@PAPER_ENV
def test_fill_without_avg_price_emits_oco_and_heals_lot_later(db, monkeypatch) -> None:
    """El broker reporta el fill sin precio medio (transitorio): el OCO nace
    (qty es verdad) pero el lote espera — jamás inventado. El ciclo
    siguiente, con el precio reportado, asimila solo (auto-reparación)."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price=None,
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()
    assert bp.broker_oco_order_id is not None
    assert _positions_count() == 0  # sin precio no hay lote

    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()
    assert bp.position is not None
    assert _positions_count() == 1
    assert bp.position.average_buy_price == Decimal("40.0000")


@PAPER_ENV
def test_assimilation_warns_on_manual_lot_collision(db, monkeypatch) -> None:
    """B4-2: si el operador registró a mano un lote ACTIVE del mismo ticker,
    la asimilación procede (la verdad del sistema) pero DELATA la colisión
    una sola vez (dedup) — los caps podrían duplicar; decisión del operador."""
    from apps.portfolio.models import Position

    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    Position.objects.create(
        company=bp.outcome.verdict.company,
        shares=Decimal("10"),
        average_buy_price=Decimal("39.0000"),
        entry_date=dj_timezone.localdate(),
        status=Position.Status.ACTIVE,  # lote manual del operador, sin póliza
    )
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )

    call_command("sync_alpaca")
    call_command("sync_alpaca")

    bp.refresh_from_db()
    assert _positions_count() == 2  # el manual vive + el autónomo nace
    collisions = SystemEvent.objects.filter(message__icontains="lote manual")
    assert collisions.count() == 1
    assert "BRKR" in collisions.get().message


@PAPER_ENV
def test_mirror_ignores_resolved_exits(db, monkeypatch) -> None:
    """R6-1: una póliza resuelta (OCO ejecutado) es historia con su evento —
    jamás cartera, jamás 'SIN POSICIÓN' en falso."""
    from apps.broker.services.mirror import run_mirror

    bp = _blueprint_row()
    TradeBlueprint.objects.filter(pk=bp.pk).update(
        order_status="FILLED",
        broker_filled_qty=Decimal("14"),
        broker_filled_avg_price=Decimal("40.0000"),
        oco_resolved_at=dj_timezone.now(),
        exit_price=Decimal("43.3000"),
        exit_kind="TP",
    )
    fake = _inject_fake_client(monkeypatch)
    fake.positions = []

    data = run_mirror()

    assert data["positions"] == []
    assert data["mismatched"] == []
    assert data["total"] == 0


@PAPER_ENV
def test_run_heartbeat_never_closes_injected_service(db, monkeypatch) -> None:
    fake = _inject_fake_client(monkeypatch)
    closed: list[int] = []
    fake._session = SimpleNamespace(close=lambda: closed.append(1))
    svc = AlpacaService()
    fake.account = _account()

    from apps.broker.services.heartbeat import run_heartbeat

    run_heartbeat(service=svc)
    assert closed == []


# --- B.3: Canibalismo Táctico (ordo amoris del sacrificio) ---------------------


def _trap(
    ticker: str,
    level: str = "BUY",
    limit: str = "40.0000",
    thesis: str = "VIGENTE",
    shares: int = 14,
    close: str | None = None,
) -> TradeBlueprint:
    """Trampa RESTING viva en el broker (pool de sacrificio). level/tesis/
    limit parametrizables para la jerarquía; `close` siembra precio diario."""
    from apps.market.models import DailyPrice

    bp = _blueprint_row(ticker=ticker)
    TribunalVerdict.objects.filter(pk=bp.outcome.verdict_id).update(verdict=level)
    VerdictOutcome.objects.filter(pk=bp.outcome_id).update(  # ty: ignore[unresolved-attribute]
        thesis_state=thesis
    )
    TradeBlueprint.objects.filter(pk=bp.pk).update(
        shares=Decimal(shares),
        limit_price=Decimal(limit),
        position_value=Decimal(shares) * Decimal(limit),
        broker_order_id=uuid.uuid4(),
        order_status="PLACED",
        broker_status="pending_new",
        entry_tif="GTC",
    )
    if close is not None:
        DailyPrice.objects.create(
            company_id=bp.outcome.verdict.company_id,
            trade_date=dj_timezone.localdate(),
            close=float(close),
        )
    bp.refresh_from_db()
    return bp


def _poor_liquidity(monkeypatch, buying_power: str):
    fake = _inject_fake_client(monkeypatch)
    fake.account = SimpleNamespace(
        equity="1000.00", cash="1000.00", buying_power=buying_power, last_equity="1000.00"
    )
    return fake


@PAPER_ENV
def test_sacrifice_hierarchy_dead_thesis_first(db, monkeypatch) -> None:
    """0º tesis muerta (la verdad manda sobre el nivel), 1º peor veredicto,
    2º mayor distancia precio↔LIMIT. (c) jamás muere si no hace falta."""
    a = _trap("AAA", level="STRONG_BUY", thesis="INVALIDADA", close="50.00")  # muerta lejos
    b = _trap("BBB", level="SPECULATIVE_BUY", thesis="VIGENTE", close="50.00")  # SPEC lejos
    c = _trap("CCC", level="BUY", thesis="VIGENTE", close="40.50")  # BUY a punto de cazar

    _poor_liquidity(monkeypatch, buying_power="50.00")
    generated = _blueprint_row(status=TradeBlueprint.Status.GENERATED)
    # need 1170 → déficit 1120: muere AAA (tesis muerta) + BBB (SPEC) —
    # exactamente 2 víctimas; (c) BUY cercana sobrevive (sacrificio mínimo)
    TradeBlueprint.objects.filter(pk=generated.pk).update(
        shares=29, position_value=Decimal("1170.00")
    )
    generated.refresh_from_db()

    call_command("emit_orders")

    _inject_fake_client(monkeypatch)
    a.refresh_from_db()
    b.refresh_from_db()
    c.refresh_from_db()
    assert a.order_status == "CANCELLED"  # tesis muerta: primera en morir
    assert b.order_status == "CANCELLED"  # SPEC: segunda
    assert c.order_status == "PLACED"  # BUY cercana: jamás muere sin necesidad
    assert SystemEvent.objects.filter(dedup_key__startswith="CANNIBAL:").count() == 2


@PAPER_ENV
def test_cannibalism_minimum_sacrifice(db, monkeypatch) -> None:
    """Déficit 510, víctima gorda de 150 (14x... no: 14 shares x 40 = 560...): con
    UNA víctima basta, la segunda vive — jamás más de lo necesario."""
    fat = _trap("FAT", level="SPECULATIVE_BUY", limit="40.0000", shares=40)  # 1600
    slim = _trap("SLM", level="BUY", limit="40.0000", shares=1)  # 40
    _poor_liquidity(monkeypatch, buying_power="100.00")
    _blueprint_row(status=TradeBlueprint.Status.GENERATED)  # need 560

    call_command("emit_orders")

    fat.refresh_from_db()
    slim.refresh_from_db()
    assert fat.order_status == "CANCELLED"  # una sola víctima cubre el déficit
    assert slim.order_status == "PLACED"  # la menor convicción restante vive
    assert SystemEvent.objects.filter(dedup_key__startswith="CANNIBAL:").count() == 1


@PAPER_ENV
def test_no_deficit_zero_cannibalism(db, monkeypatch) -> None:
    """Liquidez holgada: cero cancels, cero eventos de sacrificio."""
    _trap("AAA")
    _poor_liquidity(monkeypatch, buying_power="200000.00")

    fake = _poor_liquidity(monkeypatch, buying_power="200000.00")

    call_command("emit_orders")

    assert fake.canceled == []
    assert SystemEvent.objects.filter(dedup_key__startswith="CANNIBAL:").count() == 0


@PAPER_ENV
def test_scarcity_structural_defers_emission(db, monkeypatch) -> None:
    """Pool insuficiente: muertes insuficientes → evento ESCASEZ (dedup
    diario), póliza queda GENERATED y reintenta el próximo ciclo."""
    _trap("AAA", level="SPECULATIVE_BUY", shares=2)  # libera 80 < déficit 510
    _poor_liquidity(monkeypatch, buying_power="50.00")
    generated = _blueprint_row(status=TradeBlueprint.Status.GENERATED)

    call_command("emit_orders")

    generated.refresh_from_db()
    assert generated.order_status is None  # no emitida: diferida
    scarcity = SystemEvent.objects.filter(message__icontains="ESCASEZ")
    assert scarcity.count() == 1
    call_command("emit_orders")
    assert scarcity.count() == 1  # dedup diario: una sola voz


@PAPER_ENV
def test_cannibalize_tolerates_cancel_404(db, monkeypatch) -> None:
    """Cancel 404 (ya muerta en el broker): el sacrificio continúa y la
    re-marca local procede — idempotencia de la purga."""
    victim = _trap("AAA")
    _poor_liquidity(monkeypatch, buying_power="50.00")
    _blueprint_row(status=TradeBlueprint.Status.GENERATED)

    fake = _poor_liquidity(monkeypatch, buying_power="50.00")

    def gone(order_id):
        raise APIError('{"code": 404, "message": "order not found"}')

    fake.cancel_order_by_id = gone

    call_command("emit_orders")

    victim.refresh_from_db()
    assert victim.order_status == "CANCELLED"  # ya muerta: re-marcada localmente
    assert SystemEvent.objects.filter(dedup_key__startswith="CANNIBAL:").count() == 1


@PAPER_ENV
def test_ledger_single_account_read(db, monkeypatch) -> None:
    """§3 RFC: UNA sola lectura real del Tesoro por corrida — cancels suman
    local, submits restan local; cero re-polls del buying power."""
    _trap("AAA")
    generated_a = _blueprint_row(status=TradeBlueprint.Status.GENERATED, ticker="BRK2")
    generated_b = _blueprint_row(status=TradeBlueprint.Status.GENERATED, ticker="BRK3")
    _poor_liquidity(monkeypatch, buying_power="50.00")

    calls: list[int] = []
    fake = _inject_fake_client(monkeypatch)
    real = fake.get_account

    def counted():
        calls.append(1)
        return real()

    fake.get_account = counted  # ty: ignore[invalid-assignment]

    call_command("emit_orders")

    assert len(calls) == 1  # una lectura; el resto es aritmética local
    generated_a.refresh_from_db()
    generated_b.refresh_from_db()
    assert generated_a.order_status == "PLACED"
    assert generated_b.order_status == "PLACED"


@PAPER_ENV
def test_submit_failure_after_sacrifice_deferred_pure(db, monkeypatch) -> None:
    """Decreto: sin resurrección. El submit falla tras el sacrificio → las
    víctimas quedan muertas (CANCELLED), la pérdida se delata, y el ciclo
    siguiente emite con la liquidez liberada (diferido puro)."""
    victim = _trap("AAA")
    fake = _poor_liquidity(monkeypatch, buying_power="50.00")
    generated = _blueprint_row(status=TradeBlueprint.Status.GENERATED)

    real_submit = AlpacaService.submit_order
    attempts = {"n": 0}

    def flaky(self, bp):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("broker sin aire")
        return real_submit(self, bp)

    monkeypatch.setattr(AlpacaService, "submit_order", flaky)
    call_command("emit_orders")

    victim.refresh_from_db()
    generated.refresh_from_db()
    assert victim.order_status == "CANCELLED"  # muerta por decreto: jamás :can2
    assert generated.order_status is None  # GENERATED viva para el próximo ciclo
    lost = SystemEvent.objects.filter(message__icontains="quedan muertas por decreto")
    assert lost.count() == 1

    # el broker libera el buying power (realidad del cancel) y el ciclo
    # siguiente emite con él — la compensación natural del diferido
    fake.account.buying_power = "660.00"
    call_command("emit_orders")

    generated.refresh_from_db()
    assert generated.order_status == "PLACED"  # emitida con la liquidez liberada


@PAPER_ENV
def test_debug_sacrifice_trace(db, monkeypatch) -> None:
    a = _trap("AAA", level="STRONG_BUY", thesis="INVALIDADA", close="50.00")
    b = _trap("BBB", level="SPECULATIVE_BUY", thesis="VIGENTE", close="50.00")
    c = _trap("CCC", level="BUY", thesis="VIGENTE", close="40.50")
    _poor_liquidity(monkeypatch, buying_power="50.00")
    generated = _blueprint_row(status=TradeBlueprint.Status.GENERATED)
    from importlib import import_module

    cmd_obj = import_module("apps.broker.management.commands.emit_orders").Command()
    svc = AlpacaService()
    rank = cmd_obj._sacrifice_rank(a)
    print("RANK:", rank)
    pool = TradeBlueprint.objects.filter(
        status=TradeBlueprint.Status.RESTING, broker_order_id__isnull=False
    )
    print(
        "POOL:",
        list(pool.values_list("ticker__ticker" if False else "pk", flat=True)),
        [p.outcome.verdict.company.ticker for p in pool],
    )
    acct = svc.get_account()
    print("ACCOUNT:", acct)
    print("NEED:", generated.position_value, "LIQ:", acct["buying_power"])
    from apps.market.services.prices import latest_price

    print("PRICE AAA:", latest_price("AAA"))
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        call_command("emit_orders")
    print("EMIT OUT:", out.getvalue())
    a.refresh_from_db()
    a.refresh_from_db()
    b.refresh_from_db()
    c.refresh_from_db()
    print("AAA AFTER:", a.order_status, a.broker_status)
    print("BBB AFTER:", b.order_status, "| CCC AFTER:", c.order_status)
    print("CANNIBAL EVENTS:", SystemEvent.objects.filter(dedup_key__startswith="CANNIBAL:").count())
    print(
        "ERRORS:",
        list(SystemEvent.objects.filter(kind="error").values_list("message", flat=True)[:4]),
    )


# --- R7-1: purga de órdenes GTC zombis en el circuito STALE ---------------------


@PAPER_ENV
def test_stale_cancels_zombie_gtc_order(db, monkeypatch) -> None:
    """Tesis muerta con orden GTC viva = capital retenido sin justificación:
    el engine cancela en el broker (cancel-then-mark) y re-marca CANCELLED."""
    from apps.tactics.services.blueprint import run_blueprint_engine

    bp = _blueprint_row()  # RESTING, veredicto BUY
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    assert bp.broker_order_id is not None

    # la tesis muere con la orden aún viva en el broker (zombi)
    VerdictOutcome.objects.filter(pk=bp.outcome_id).update(  # ty: ignore[unresolved-attribute]
        thesis_state="INVALIDADA"
    )
    stats = run_blueprint_engine(service=AlpacaService())

    bp.refresh_from_db()
    assert stats["zombies"] == 1
    assert bp.status == "STALE"
    assert bp.order_status == "CANCELLED"
    assert bp.broker_status == "cancelled:stale"
    assert fake.canceled == [bp.broker_order_id]
    latest = SystemEvent.objects.order_by("-created_at").first()
    assert latest is not None
    assert "zombi" in latest.message


@PAPER_ENV
def test_stale_without_order_touches_no_network(db, monkeypatch) -> None:
    """Póliza sin orden en el broker: STALE puro, cero red, cero cancels."""
    from apps.tactics.services.blueprint import run_blueprint_engine

    bp = _blueprint_row()  # RESTING sin broker_order_id
    fake = _inject_fake_client(monkeypatch)
    VerdictOutcome.objects.filter(pk=bp.outcome_id).update(  # ty: ignore[unresolved-attribute]
        thesis_state="VENCIDA"
    )

    stats = run_blueprint_engine(service=AlpacaService())

    bp.refresh_from_db()
    assert stats["zombies"] == 0
    assert bp.status == "STALE"
    assert fake.canceled == []


@PAPER_ENV
def test_stale_zombie_survives_broker_crash_and_retries(db, monkeypatch) -> None:
    """Broker caído: el zombi NO se marca STALE (queda para reintento), el
    fallo se delata, y el run siguiente completa la purga (self-healing)."""
    from apps.tactics.services.blueprint import run_blueprint_engine

    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    VerdictOutcome.objects.filter(pk=bp.outcome_id).update(  # ty: ignore[unresolved-attribute]
        thesis_state="INVALIDADA"
    )

    real_cancel = fake.cancel_order_by_id
    purge = {"n": 0}

    def down(order_id):
        purge["n"] += 1
        if purge["n"] == 1:
            raise RuntimeError("broker caído")
        return real_cancel(order_id)

    fake.cancel_order_by_id = down  # ty: ignore[invalid-assignment]
    run_blueprint_engine(service=AlpacaService())
    bp.refresh_from_db()
    assert bp.status == "RESTING"  # jamás STALE sin la orden muerta
    assert SystemEvent.objects.filter(message__icontains="stale_cancel_zombie").exists()

    run_blueprint_engine(service=AlpacaService())  # el broker respira
    bp.refresh_from_db()
    assert bp.status == "STALE"
    assert fake.canceled == [bp.broker_order_id]


# --- Curación L3-1: la colisión de realidades (fills parciales y 422) ----------


def _seed_order_response(fake, order_id, filled_qty, avg="39.9000", status="canceled"):
    """El broker responde el GET post-cancel: la verdad material."""
    fake.order_responses[order_id] = SimpleNamespace(
        id=order_id, status=status, filled_qty=filled_qty, filled_avg_price=avg
    )


@PAPER_ENV
def test_cannibalize_preserves_partial_fill(db, monkeypatch) -> None:
    """Cancel de una orden con fill parcial: las 5 acciones compradas son
    reales — la póliza pasa a FILLED (jamás CANCELLED), el lote nace y el
    OCO la escuda en el sync siguiente. El ledger solo libera lo NO llenado."""
    victim = _trap("AAA")
    _blueprint_row(status=TradeBlueprint.Status.GENERATED)
    fake = _poor_liquidity(monkeypatch, buying_power="200.00")  # déficit 360
    _seed_order_response(fake, victim.broker_order_id, filled_qty="5")
    # la orden post-cancel es visible para el Vigía (get_orders_all)
    fake.orders[victim.broker_order_id] = SimpleNamespace(
        id=victim.broker_order_id,
        status=OrderStatus.CANCELED,
        filled_qty="5",
        filled_avg_price="39.9000",
    )

    call_command("emit_orders")

    victim.refresh_from_db()
    assert victim.order_status == "FILLED"  # jamás CANCELLED con acciones vivas
    assert victim.broker_filled_qty == Decimal("5.0000")
    assert victim.broker_filled_avg_price == Decimal("39.9000")
    assert SystemEvent.objects.filter(dedup_key__startswith="CANNIBAL:").count() == 1

    # el Vigía escuda el lote real en el ciclo siguiente
    from apps.portfolio.models import Position

    call_command("sync_alpaca")
    victim.refresh_from_db()
    assert victim.broker_oco_order_id is not None
    assert Position.objects.filter(company__ticker="AAA").count() == 1
    lot = Position.objects.get(company__ticker="AAA")
    assert lot.shares == Decimal("5.0000")
    assert lot.average_buy_price == Decimal("39.9000")


@PAPER_ENV
def test_stale_purge_preserves_partial_fill(db, monkeypatch) -> None:
    """La purga R7-1 con fill parcial: FILLED (nunca STALE) — las acciones
    son tuyas aunque la tesis muera; el OCO gestionará la salida."""
    from apps.tactics.services.blueprint import run_blueprint_engine

    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    VerdictOutcome.objects.filter(pk=bp.outcome_id).update(  # ty: ignore[unresolved-attribute]
        thesis_state="INVALIDADA"
    )
    _seed_order_response(fake, bp.broker_order_id, filled_qty="5")
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.CANCELED,
        filled_qty="5",
        filled_avg_price="39.9000",
    )

    run_blueprint_engine(service=AlpacaService())

    bp.refresh_from_db()
    assert bp.status == "RESTING"  # jamás STALE con acciones vivas
    assert bp.order_status == "FILLED"
    assert bp.broker_filled_qty == Decimal("5.0000")

    from apps.portfolio.models import Position

    call_command("sync_alpaca")
    bp.refresh_from_db()
    assert bp.broker_oco_order_id is not None  # el escudo llegó al parcial
    assert Position.objects.filter(company__ticker="BRKR").count() == 1


@PAPER_ENV
def test_cannibalize_422_already_filled_aborts_sacrifice(db, monkeypatch) -> None:
    """HTTP 422 'already filled': el mercado tocó el precio antes del DELETE.
    El sacrificio ABORTA (víctima intacta, cero CANNIBAL) y delega al Vigía
    la asimilación del lote real — jamás se mutila una orden llenada."""
    victim = _trap("AAA")
    _blueprint_row(status=TradeBlueprint.Status.GENERATED)
    fake = _poor_liquidity(monkeypatch, buying_power="50.00")

    def filled_before_delete(order_id):
        raise APIError(
            '{"code": 422, "message": "order cannot be cancelled as it has been filled"}'
        )

    fake.cancel_order_by_id = filled_before_delete

    call_command("emit_orders")

    victim.refresh_from_db()
    assert victim.order_status == "PLACED"  # intacta: el Vigía la asimilará
    assert SystemEvent.objects.filter(dedup_key__startswith="CANNIBAL:").count() == 0
    assert SystemEvent.objects.filter(message__icontains="ESCASEZ").count() == 1


@PAPER_ENV
def test_stale_purge_422_defers_and_heals(db, monkeypatch) -> None:
    """422 en la purga R7-1: error dedup, la póliza queda viva para que el
    Vigía asimile; el run siguiente completa la purga de la entera."""
    from apps.tactics.services.blueprint import run_blueprint_engine

    victim = _trap("AAA", thesis="INVALIDADA")  # zombi con fill... entero
    whole = _trap("BBB", thesis="INVALIDADA")
    fake = _inject_fake_client(monkeypatch)

    real_cancel = fake.cancel_order_by_id
    attempts = {"n": 0}

    def filled_first(order_id):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise APIError('{"code": 422, "message": "already filled"}')
        return real_cancel(order_id)

    fake.cancel_order_by_id = filled_first  # ty: ignore[invalid-assignment]

    run_blueprint_engine(service=AlpacaService())
    victim.refresh_from_db()
    assert victim.status == "RESTING"  # el 422 abortó la purga (delatada)

    run_blueprint_engine(service=AlpacaService())  # el broker ya respondió
    victim.refresh_from_db()
    whole.refresh_from_db()
    assert victim.status == "STALE"
    assert victim.order_status == "CANCELLED"
    assert whole.status == "STALE"
    assert whole.order_status == "CANCELLED"


# --- B.4: El Escudo Dinámico (trinquete: el SL jamás retrocede) ----------------


def _to_trail_state(monkeypatch, price: str):
    """Póliza FILLED con OCO vivo (NO resuelto) + precio de mercado listo."""
    from apps.market.models import DailyPrice

    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")  # FILLED + OCO vivo (new)
    DailyPrice.objects.create(
        company_id=bp.outcome.verdict.company_id,
        trade_date=dj_timezone.localdate(),
        close=float(price),
    )
    bp.refresh_from_db()
    return bp


@PAPER_ENV
def test_trailing_raises_shield_after_full_advance(db, monkeypatch) -> None:
    """Avance >= 2xATR: el trinquete sube SL y expande TP — jamás un solo
    movimiento parcial del escudo (se re-emite OCO completo versionado)."""
    from apps.broker.services.trailing import run_trailing

    bp = _to_trail_state(monkeypatch, price="46.00")  # avance 6.0 >= 2x1.10
    old_oco = bp.broker_oco_order_id
    fake = _inject_fake_client(monkeypatch)
    fake.orders[old_oco] = SimpleNamespace(  # el OCO viejo vivo para el Vigía
        id=old_oco, status=OrderStatus.NEW, filled_qty=None, filled_avg_price=None
    )

    stats = run_trailing()

    bp.refresh_from_db()
    assert stats["trailing"] == 1
    assert bp.sl_price == Decimal("44.0000")  # 46.00 - 2x1.00 (ROUND_DOWN 4dp)
    assert bp.tp_price == Decimal("49.0000")  # 46.00 + 1.5x(46.00-44.00)
    assert bp.broker_oco_order_id != old_oco  # OCO re-emitido versionado
    assert fake.canceled == [old_oco]
    assert (
        SystemEvent.objects.filter(dedup_key__startswith=f"TRAIL:{bp.broker_oco_order_id}").count()
        == 1
    )


@PAPER_ENV
def test_trailing_never_relaxes_a_loser(db, monkeypatch) -> None:
    """Precio caído: cero modificaciones, cero cancels — el sistema tiene
    PROHIBIDO darle respiro a un perdedor."""
    from apps.broker.services.trailing import run_trailing

    bp = _to_trail_state(monkeypatch, price="36.00")  # avance negativo
    old_oco = bp.broker_oco_order_id
    old_sl, old_tp = bp.sl_price, bp.tp_price

    stats = run_trailing()

    bp.refresh_from_db()
    assert stats["trailing"] == 0
    assert stats["skipped"] == 1
    assert bp.sl_price == old_sl
    assert bp.tp_price == old_tp
    assert bp.broker_oco_order_id == old_oco
    fake = _inject_fake_client(monkeypatch)
    assert fake.canceled == []


@PAPER_ENV
def test_trailing_requires_full_advance(db, monkeypatch) -> None:
    """Avance < 2xATR: el escudo no se toca."""
    from apps.broker.services.trailing import run_trailing

    bp = _to_trail_state(monkeypatch, price="41.00")  # avance 1.0 < 2.2
    old_oco = bp.broker_oco_order_id

    stats = run_trailing()

    bp.refresh_from_db()
    assert stats["trailing"] == 0
    assert bp.broker_oco_order_id == old_oco


@PAPER_ENV
def test_trailing_without_price_is_patient(db, monkeypatch) -> None:
    """Sin precio de mercado: nada se toca (jamás se inventa)."""
    from apps.broker.services.trailing import run_trailing

    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    old_sl = bp.sl_price

    stats = run_trailing()

    bp.refresh_from_db()
    assert stats["skipped"] == 1
    assert bp.sl_price == old_sl


@PAPER_ENV
def test_trailing_ignores_stale_price(db, monkeypatch) -> None:
    """Auditoría 2026-10-19: el close del 11-oct movía el escudo el 16-oct.
    Precio caduco → no se ratcheta (mejor saltar que mover el escudo a ciegas)."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.broker.services.trailing import run_trailing
    from apps.market.models import DailyPrice

    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    old_sl = bp.sl_price
    # precio que dispararía el trinquete, pero VIEJO (hace 20 días)
    company = bp.outcome.verdict.company
    DailyPrice.objects.create(
        company=company,
        trade_date=timezone.now().date() - timedelta(days=20),
        open=60.0,
        high=60.0,
        low=60.0,
        close=60.0,
        volume=1000,
    )

    stats = run_trailing()

    bp.refresh_from_db()
    assert stats["trailing"] == 0
    assert stats["skipped"] == 1
    assert bp.sl_price == old_sl


@PAPER_ENV
def test_trailing_resubmit_failure_delates_and_retries(db, monkeypatch) -> None:
    """El re-submit del OCO falla: el escudo queda delatado (error dedup) y
    el run siguiente completa el trinquete (la póliza reintenta cualificada)."""
    from apps.broker.services.trailing import run_trailing

    bp = _to_trail_state(monkeypatch, price="46.00")
    old_oco, old_sl, old_tp = bp.broker_oco_order_id, bp.sl_price, bp.tp_price

    real_submit = AlpacaService.submit_oco
    attempts = {"n": 0}

    def flaky(self, blueprint, qty, cid_suffix=":oco"):
        attempts["n"] += 1
        if attempts["n"] <= 2:  # el retry incorporado absorbe el primero
            raise RuntimeError("broker sin aire")
        return real_submit(self, blueprint, qty, cid_suffix)

    monkeypatch.setattr(AlpacaService, "submit_oco", flaky)
    run_trailing()

    bp.refresh_from_db()
    assert bp.sl_price == old_sl
    assert bp.tp_price == old_tp
    assert bp.broker_oco_order_id == old_oco
    assert SystemEvent.objects.filter(message__icontains="trailing_resubmit").count() == 1

    run_trailing()  # el broker respira: el trinquete completo

    bp.refresh_from_db()
    assert bp.sl_price == Decimal("44.0000")
    assert bp.broker_oco_order_id != old_oco


@PAPER_ENV
def test_trailing_422_means_exit_already_filled(db, monkeypatch) -> None:
    """422 al cancelar el OCO = la salida YA ocurrió: el trinquete aborta
    (sin tocar nada) y delega al Vigía la resolución del exit."""
    from apps.broker.services.trailing import run_trailing

    bp = _to_trail_state(monkeypatch, price="46.00")
    old_oco, old_sl = bp.broker_oco_order_id, bp.sl_price

    def gone(order_id):
        raise APIError(
            '{"code": 422, "message": "order cannot be cancelled as it has been filled"}'
        )

    fake = _inject_fake_client(monkeypatch)
    fake.cancel_order_by_id = gone  # ty: ignore[invalid-assignment]

    stats = run_trailing()

    bp.refresh_from_db()
    assert stats["trailing"] == 0
    assert stats["errors"] == 1
    assert bp.sl_price == old_sl
    assert bp.broker_oco_order_id == old_oco


@PAPER_ENV
def test_trailing_is_idempotent_after_ratchet(db, monkeypatch) -> None:
    """Segunda corrida con el mismo precio: el candidato IGUALA al SL actual →
    el trinquete (>) lo niega — cero mods, cero cancels, un solo escudo."""
    from apps.broker.services.trailing import run_trailing

    bp = _to_trail_state(monkeypatch, price="46.00")
    run_trailing()
    bp.refresh_from_db()
    new_oco = bp.broker_oco_order_id

    fake = _inject_fake_client(monkeypatch)
    fake.orders[new_oco] = SimpleNamespace(
        id=new_oco, status=OrderStatus.NEW, filled_qty=None, filled_avg_price=None
    )
    stats = run_trailing()

    bp.refresh_from_db()
    assert stats["trailing"] == 0
    assert bp.broker_oco_order_id == new_oco  # un solo escudo, jamás dos


@PAPER_ENV
def test_trailing_endpoint_200_and_fail_loud(db, monkeypatch) -> None:
    _inject_fake_client(monkeypatch)
    response = Client().post("/api/v1/broker/trailing")
    assert response.status_code == 200
    assert response.json()["checked"] == 0

    with patch(
        "apps.broker.services.trailing.run_trailing",
        side_effect=RuntimeError("catástrofe"),
    ):
        response = Client().post("/api/v1/broker/trailing")
    assert response.status_code == 500


# --- L4-1: la tormenta 429 (fail-fast y aborto de corrida) ---------------------


def _rate_limited(order_id):
    raise APIError('{"code": 429, "message": "rate limit exceeded"}')


@PAPER_ENV
def test_trailing_429_aborts_whole_run(db, monkeypatch) -> None:
    """429 en el primer cancel: la corrida entera SE ABORTA (las demás
    posiciones jamás se tocan — sus escudos viven) y delata con dedup."""
    from apps.broker.services.trailing import run_trailing

    _to_trail_state(monkeypatch, price="46.00")  # trampa 1 (429 aquí)
    second = _blueprint_row(ticker="BRK2")
    TradeBlueprint.objects.filter(pk=second.pk).update(
        order_status="FILLED",
        broker_filled_qty=Decimal("10"),
        broker_filled_avg_price=Decimal("40.0000"),
        broker_oco_order_id=uuid.uuid4(),
        oco_resolved_at=None,
    )
    from apps.market.models import DailyPrice

    DailyPrice.objects.create(
        company_id=second.outcome.verdict.company_id,
        trade_date=dj_timezone.localdate(),
        close=46.0,
    )
    fake = _inject_fake_client(monkeypatch)
    attempts = {"n": 0}

    def limited(order_id):
        attempts["n"] += 1
        raise APIError('{"code": 429, "message": "rate limit exceeded"}')

    fake.cancel_order_by_id = limited  # ty: ignore[invalid-assignment]

    stats = run_trailing()

    assert stats["errors"] == 1
    assert stats["trailing"] == 0
    # solo UN cancel intentado: el aborto protegió a la segunda posición
    assert attempts["n"] == 1
    second.refresh_from_db()
    assert second.sl_price == Decimal("37.8000")  # su escudo jamás se tocó
    assert SystemEvent.objects.filter(message__icontains="trailing_rate_limited").count() == 1


@PAPER_ENV
def test_trailing_submit_429_fails_fast_no_retry_burn(db, monkeypatch) -> None:
    """429 en el re-submit: SIN segunda tirada (reintentar en 429 = auto-
    penalización) — error delatado y diferido; el Vigía re-escudará."""
    from apps.broker.services.trailing import run_trailing

    bp = _to_trail_state(monkeypatch, price="46.00")
    old_oco = bp.broker_oco_order_id
    fake = _inject_fake_client(monkeypatch)
    fake.cancel_order_by_id = lambda oid: None  # ty: ignore[invalid-assignment]  # el cancel pasa

    real_submit = AlpacaService.submit_oco
    submits = {"n": 0}

    def limited(self, blueprint, qty, cid_suffix=":oco"):
        submits["n"] += 1
        raise APIError('{"code": 429, "message": "rate limit"}')

    monkeypatch.setattr(AlpacaService, "submit_oco", limited)
    run_trailing()

    bp.refresh_from_db()
    assert submits["n"] == 1  # fail-fast: jamás segunda tirada en 429
    assert bp.sl_price == Decimal("37.8000")  # jamás re-marca a medias
    assert bp.broker_oco_order_id == old_oco
    _ = real_submit


# --- L4-2: el auto-re-escudo del Vigía (delata Y cura) -------------------------


@PAPER_ENV
def test_vigia_auto_re_shields_naked_position(db, monkeypatch) -> None:
    """OCO cancelado sin resolver (desnudez del trailing): el Vigía delata
    (SIN ESCUDO) Y re-escuda — OCO nuevo con sl/tp vigentes y cid versionado.
    El run siguiente ve el escudo vivo: cero repeticiones."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()
    old_oco = bp.broker_oco_order_id
    _seed_oco_state(fake, old_oco, OrderStatus.CANCELED, legs=[])
    fake.orders[old_oco] = SimpleNamespace(
        id=old_oco, status=OrderStatus.CANCELED, filled_qty=None, filled_avg_price=None
    )

    call_command("sync_alpaca")

    bp.refresh_from_db()
    # delata...
    assert SystemEvent.objects.filter(message__icontains="SIN escudo").exists()
    # ...y cura: OCO nuevo con sl/tp vigentes, cid versionado
    assert bp.broker_oco_order_id != old_oco
    new_oco = bp.broker_oco_order_id
    fake.orders[new_oco] = SimpleNamespace(
        id=new_oco, status=OrderStatus.NEW, filled_qty=None, filled_avg_price=None
    )
    assert SystemEvent.objects.filter(dedup_key__startswith=f"RESHIELD:{new_oco}").count() == 1
    submitted_ocos = [
        r
        for r in fake.responses
        if str(getattr(r, "client_order_id", "")).startswith(str(client_order_id(bp.pk))[:8])
    ]
    assert submitted_ocos  # el nuevo OCO viajó con cid versionado

    call_command("sync_alpaca")  # escudo vivo: cero repeticiones
    bp.refresh_from_db()
    assert bp.broker_oco_order_id == new_oco


@PAPER_ENV
def test_vigia_reshield_failure_delates_and_retries(db, monkeypatch) -> None:
    """El re-escudo falla (broker sin aire): la desnudez queda delatada, la
    póliza reintenta cualificada, y el siguiente ciclo completa la cura."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()
    old_oco = bp.broker_oco_order_id
    fake.orders[old_oco] = SimpleNamespace(
        id=old_oco, status=OrderStatus.CANCELED, filled_qty=None, filled_avg_price=None
    )

    real_submit = AlpacaService.submit_oco
    attempts = {"n": 0}

    def down(self, blueprint, qty, cid_suffix=":oco"):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("broker sin aire")
        return real_submit(self, blueprint, qty, cid_suffix)

    monkeypatch.setattr(AlpacaService, "submit_oco", down)

    call_command("sync_alpaca")  # la cura falla: delatada
    bp.refresh_from_db()
    assert bp.broker_oco_order_id == old_oco  # jamás re-marca a ciegas
    assert SystemEvent.objects.filter(message__icontains="fallo en re-escudo").count() == 1

    call_command("sync_alpaca")  # el broker respira: cura completa
    bp.refresh_from_db()
    assert bp.broker_oco_order_id != old_oco


# --- Auditoría Holística: L5-2 (fuga de secretos) y L5-1 (purga por edad) -----


@PAPER_ENV
def test_telegram_never_leaks_token_in_logs(db, monkeypatch, caplog) -> None:
    """L5-2: un ConnectError se registra SOLO por su tipo — la URL con el
    bot-token muere dentro del helper y jamás llega a logs/Sentry."""
    import logging as logging_mod

    import httpx

    from apps.core.services import alerts as alerts_mod

    monkeypatch.setattr(alerts_mod.settings, "TELEGRAM_BOT_TOKEN", "SECRETTOKEN123")
    monkeypatch.setattr(alerts_mod.settings, "TELEGRAM_CHAT_ID", "12345")

    called = []

    def boom(url=None, **kwargs):
        called.append(url)
        request = httpx.Request("POST", url or alerts_mod.TELEGRAM_API)
        raise httpx.ConnectError(
            f"error al enviar una solicitud a {url or alerts_mod.TELEGRAM_API}",
            request=request,
        )

    monkeypatch.setattr(alerts_mod.httpx, "post", boom)
    # el autouse _no_telegram del conftest stub-a la función — el test debe
    # ejercitar la REAL: reload del módulo (el patch de httpx.post persiste:
    # el módulo recargado rebindea el MISMO httpx ya parcheado).
    import importlib

    importlib.reload(alerts_mod)

    with caplog.at_level(logging_mod.WARNING, logger="apps.core.services.alerts"):
        sent = alerts_mod.send_telegram_alert("prueba")

    assert called  # la función REAL corrió: el boom fue invocado
    assert sent is False
    assert "SECRETTOKEN123" not in caplog.text
    assert "bot" not in caplog.text
    assert "ConnectError" in caplog.text  # el tipo del error sí queda


@PAPER_ENV
def test_unknown_old_order_is_purged(db, monkeypatch) -> None:
    """L5-1: orden ABIERTA sin dueño con edad > 10 min = huérfano de crash
    (ventana de vuelo de emit = segundos) → auto-cancel + evento de purga."""
    ghost = uuid.uuid4()
    fake = _inject_fake_client(monkeypatch)
    fake.orders[ghost] = SimpleNamespace(
        id=ghost,
        status=OrderStatus.NEW,
        filled_qty=None,
        filled_avg_price=None,
        created_at=dj_timezone.now() - timedelta(minutes=15),
    )

    call_command("sync_alpaca")

    assert fake.canceled == [ghost]  # aniquilación automática
    assert SystemEvent.objects.filter(dedup_key__startswith=f"ORPHAN_PURGED:{ghost}").exists()

    call_command("sync_alpaca")  # idempotente: ya purgada, una sola voz
    assert SystemEvent.objects.filter(dedup_key__startswith=f"ORPHAN_PURGED:{ghost}").count() == 1


@PAPER_ENV
def test_unknown_young_order_is_only_flagged(db, monkeypatch) -> None:
    """Orden joven (< gracia): la carrera emit→save está viva — solo delata,
    jamás cancela (la ley B8 protege las órdenes en vuelo)."""
    ghost = uuid.uuid4()
    fake = _inject_fake_client(monkeypatch)
    fake.orders[ghost] = SimpleNamespace(
        id=ghost,
        status=OrderStatus.NEW,
        filled_qty=None,
        filled_avg_price=None,
        created_at=dj_timezone.now() - timedelta(seconds=30),
    )

    call_command("sync_alpaca")

    assert fake.canceled == []  # jamás cancela en la ventana de vuelo
    assert SystemEvent.objects.filter(dedup_key__startswith=f"BROKER:unknown:{ghost}").exists()
    assert not SystemEvent.objects.filter(dedup_key__startswith=f"ORPHAN_PURGED:{ghost}").exists()


@PAPER_ENV
def test_purge_failure_delates_and_retries(db, monkeypatch) -> None:
    """El cancel de la purga falla (broker caído): error delatado y el run
    siguiente completa la aniquilación (self-healing)."""
    ghost = uuid.uuid4()
    fake = _inject_fake_client(monkeypatch)
    fake.orders[ghost] = SimpleNamespace(
        id=ghost,
        status=OrderStatus.NEW,
        filled_qty=None,
        filled_avg_price=None,
        created_at=dj_timezone.now() - timedelta(minutes=15),
    )

    real_cancel = fake.cancel_order_by_id
    attempts = {"n": 0}

    def down(order_id):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("broker caído")
        return real_cancel(order_id)

    fake.cancel_order_by_id = down  # ty: ignore[invalid-assignment]

    call_command("sync_alpaca")
    assert attempts["n"] == 1
    assert SystemEvent.objects.filter(dedup_key__startswith=f"ORPHAN_PURGED:{ghost}").count() == 0

    call_command("sync_alpaca")  # el broker respira
    assert attempts["n"] == 2
    assert SystemEvent.objects.filter(dedup_key__startswith=f"ORPHAN_PURGED:{ghost}").count() == 1


@PAPER_ENV
def test_shield_oco_is_never_orphan(db, monkeypatch) -> None:
    """La lección de la purga en producción: los padres OCO son órdenes
    top-level con id propio — el escudo JAMÁS es huérfano, por viejo que sea."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()
    oco_id = bp.broker_oco_order_id
    # el escudo vive desde ayer: edad > gracia, id ajeno a known_ids de entradas
    fake.orders[oco_id] = SimpleNamespace(
        id=oco_id,
        status=OrderStatus.NEW,
        filled_qty=None,
        filled_avg_price=None,
        created_at=dj_timezone.now() - timedelta(hours=26),
    )

    call_command("sync_alpaca")

    assert fake.canceled == []  # jamás se purga el escudo
    assert not SystemEvent.objects.filter(dedup_key__startswith=f"ORPHAN_PURGED:{oco_id}").exists()
    bp.refresh_from_db()
    assert bp.broker_oco_order_id == oco_id  # el escudo sigue vivo


@PAPER_ENV
def test_pending_cancel_limbo_with_unfillable_legs_re_shields(db, monkeypatch) -> None:
    """El limbo de papel de Alpaca (hallazgo en producción): parent
    pending_cancel con pierna held jamás se asienta — la verdad de las
    piernas lo mata y el Vigía re-escuda. Pierna NEW (llenable) se respeta."""
    bp = _blueprint_row()
    fake = _inject_fake_client(monkeypatch)
    call_command("emit_orders")
    bp.refresh_from_db()
    fake.orders[bp.broker_order_id] = SimpleNamespace(
        id=bp.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()
    old_oco = bp.broker_oco_order_id

    held_leg = SimpleNamespace(status=OrderStatus.HELD, order_type="limit", filled_avg_price=None)
    fake.orders[old_oco] = SimpleNamespace(
        id=old_oco,
        status=OrderStatus.PENDING_CANCEL,
        legs=[held_leg],
        filled_qty=None,
        filled_avg_price=None,
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()
    assert bp.broker_oco_order_id != old_oco  # re-escudado desde el limbo
    assert SystemEvent.objects.filter(message__icontains="LIMBO").exists()

    # control doctrinal: pierna NEW (llenable) se respeta — jamás doble escudo
    bp2 = _blueprint_row(ticker="BRK2")
    call_command("emit_orders")
    bp2.refresh_from_db()
    fake.orders[bp2.broker_order_id] = SimpleNamespace(
        id=bp2.broker_order_id,
        status=OrderStatus.FILLED,
        filled_qty="14",
        filled_avg_price="40.0000",
    )
    call_command("sync_alpaca")
    bp2.refresh_from_db()
    oco2 = bp2.broker_oco_order_id
    new_leg = SimpleNamespace(status=OrderStatus.NEW, order_type="limit", filled_avg_price=None)
    fake.orders[oco2] = SimpleNamespace(
        id=oco2,
        status=OrderStatus.PENDING_CANCEL,
        legs=[new_leg],
        filled_qty=None,
        filled_avg_price=None,
    )
    call_command("sync_alpaca")
    bp2.refresh_from_db()
    assert bp2.broker_oco_order_id == oco2  # el limbo con pierna viva se respeta


@PAPER_ENV
def test_batch_carries_oco_legs(db, monkeypatch) -> None:
    """L5-prod (bombas latentes en serie): el batch con nested=False
    devuelve el OCO padre con legs=None — la primera salida real
    crashearía _resolve_oco y el limbo pending_cancel jamás se curaría.
    nested=True trae la verdad completa."""
    fake = _inject_fake_client(monkeypatch)
    captured: list = []
    real_get_orders = fake.get_orders

    def capture_get_orders(filter):
        captured.append(filter)
        return real_get_orders(filter)

    fake.get_orders = capture_get_orders  # ty: ignore[invalid-assignment]

    call_command("sync_alpaca")

    assert captured
    assert captured[0].nested is True


@PAPER_ENV
def test_broker_emit_endpoint_places_orders_and_returns_stats(db, monkeypatch) -> None:
    """El 08 encadena la emisión: endpoint comparte el command con el CLI."""
    from django.test import Client

    monkeypatch.setattr("apps.core.api_orchestration.send_telegram_alert", lambda text: True)
    _blueprint_row()
    _inject_fake_client(monkeypatch)

    response = Client().post("/api/v1/broker/emit")

    assert response.status_code == 200
    body = response.json()
    assert body["emitted"] == 1
    bp = TradeBlueprint.objects.first()
    assert bp is not None
    assert bp.broker_order_id is not None


@PAPER_ENV
def test_broker_emit_endpoint_skips_when_already_running(db, monkeypatch) -> None:
    """Single-flight: el 2º trigger concurrente no duplica órdenes."""
    from django.test import Client

    import apps.core.api_orchestration as orch

    _blueprint_row()
    _inject_fake_client(monkeypatch)
    called: list[int] = []

    def slow_handle(self, *args, **kw):
        called.append(1)
        self.stats = {"emitted": 1, "rejected": 0, "skipped": 0, "errors": 0}

    monkeypatch.setattr("apps.broker.management.commands.emit_orders.Command.handle", slow_handle)
    orch._emit_running.set()

    response = Client().post("/api/v1/broker/emit")

    assert response.status_code == 200
    assert response.json() == {"skipped": True, "reason": "emisión ya en curso"}
    assert called == []
    orch._emit_running.clear()


def _activities_serve(monkeypatch, pages: list[list[dict]]) -> list[dict]:
    """httpx.get fake que sirve páginas SIN header de paginación (la verdad
    del endpoint /v2/account/activities en producción). Devuelve los params
    de cada llamada para auditar el cursor."""
    calls: list[dict] = []

    def serve(url, params=None, headers=None, timeout=None):
        p = dict(params or {})
        calls.append(p)
        page = pages[len(calls) - 1] if len(calls) <= len(pages) else []
        return httpx.Response(200, json=page, request=httpx.Request("GET", url))

    monkeypatch.setattr("apps.broker.alpaca_service.httpx.get", serve)
    return calls


def _buy_activity(i: int) -> dict:
    # Fecha relativa: ruido de página 1 DENTRO de la ventana de 30d del sync
    # (fechas hardcodeadas salían de la ventana con el calendario).
    from datetime import timedelta as _td

    from django.utils import timezone as dj_tz

    stamp = dj_tz.now() - _td(days=29 - i // 24, hours=23 - (i % 24))
    return {
        "id": f"buy-{i}",
        "activity_type": "FILL",
        "symbol": "ZZZZ",
        "side": "buy",
        "qty": "1",
        "price": "40.00",
        "cum_qty": "1",
        "order_id": "00000000-0000-0000-0000-000000000001",
        "transaction_time": stamp.isoformat(),
        "order_status": "filled",
    }


@PAPER_ENV
def test_get_trade_activities_paginates_without_next_page_token(monkeypatch) -> None:
    """Hallazgo producción 2026-09-21: el endpoint de activities NO emite
    header de paginación — el fetch se congelaba en la primera página de 100
    y toda salida posterior era invisible para el Vigía (7 stop-outs sin
    reconciliar, re-escudo 422 en loop). Pagina por cursor de timestamp.

    Fechas RELATIVAS (podredumbre temporal del 19-oct): los fixtures
    hardcodeados (2026-08-22/2026-09-05) salieron de la ventana de 30d del
    sync y el test dejó de reproducir el bug que documenta."""
    from datetime import datetime, timedelta

    from django.utils import timezone as dj_tz

    from apps.broker.alpaca_service import AlpacaService

    page1 = [_buy_activity(i) for i in range(100)]
    page2 = [_sell_fill(uuid.uuid4(), "37.80")]
    calls = _activities_serve(monkeypatch, [page1, page2])

    after = dj_tz.now() - timedelta(days=29)
    out = AlpacaService.__new__(AlpacaService).get_trade_activities(after=after)

    assert len(out) == 101
    assert calls[0]["page_size"] == 100
    # el cursor de la 2a llamada = timestamp EXCLUSIVO del último de la 1a
    expected_cursor = datetime.fromisoformat(page1[-1]["transaction_time"]).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    assert calls[1]["after"] == expected_cursor


@PAPER_ENV
def test_exit_beyond_first_activity_page_resolves(db, monkeypatch) -> None:
    """Producción 2026-09-21: la página de 100 activities congelada en el
    pasado dejaba los stop-outs/TP del 14-18 sep invisibles — el Vigía
    re-escudaba cadáveres (422 'oco orders must be exit orders') y el sync
    marcaba 7 errores por ciclo sin avanzar. Con la salida en la página 2,
    el OCO se resuelve: sin re-escudo, sin churn."""
    real_gta = AlpacaService.get_trade_activities  # el real, antes del fake
    bp, fake = _run_to_open_oco(monkeypatch)
    old_oco = bp.broker_oco_order_id
    _seed_oco_state(fake, old_oco, OrderStatus.CANCELED, legs=[])
    fake.positions = []
    # _inject_fake_client parchea el método get_trade_activities — restauro
    # el real para que la paginación httpx (el subject del bug) corra.
    monkeypatch.setattr(AlpacaService, "get_trade_activities", real_gta)
    _activities_serve(
        monkeypatch,
        [
            [_buy_activity(i) for i in range(100)],
            [_sell_fill(old_oco, "37.80")],
        ],
    )
    call_command("sync_alpaca")
    bp.refresh_from_db()

    assert bp.exit_kind == "SL"
    assert bp.oco_resolved_at is not None
    assert bp.broker_oco_order_id == old_oco  # jamás re-escudo sobre el cadáver
    assert SystemEvent.objects.filter(message__icontains="SIN escudo").count() == 0


@PAPER_ENV
def test_vigia_exit_alert_has_sign_icon(db, monkeypatch) -> None:
    """Icono de signo en el digest del Vigía: 🟢 ganancia, 🔴 pérdida —
    el operador lee el balance de la tanda sin abrir la calculadora."""
    sent: list[str] = []

    def capture(text: str) -> bool:
        sent.append(text)
        return True

    bp, fake = _run_to_open_oco(monkeypatch)
    old_oco = bp.broker_oco_order_id
    _seed_oco_state(fake, old_oco, OrderStatus.CANCELED, legs=[])
    fake.activities = [_sell_fill(old_oco, "44.00")]  # > TP 43.30 → TP con +
    fake.positions = []
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", capture)

    call_command("sync_alpaca")

    line = next(ln for ln in sent[0].splitlines() if "SALIDA" in ln)
    assert "🟢" in line
    assert "+" in line
