"""Purga del cementerio (Reapertura Táctica 2026-09-07).

Comando de un solo uso: aniquila las órdenes RESTING imposibles (LIMITs a
70-500% del mercado que el viejo subsuelo FV-3xATR fabricó). Cancela en
Alpaca (tolerante a 404) y marca CANCELLED local. Idempotente: re-run sobre
un cementerio ya purgado = cero acción.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from unittest.mock import patch

import pytest
from alpaca.common.exceptions import APIError
from django.core.management import call_command

from apps.core.models import SystemEvent
from apps.tactics.models import TradeBlueprint
from tests.tactics_helpers import make_anchor, make_company, make_prices, make_verdict

D = Decimal

pytestmark = pytest.mark.django_db


class _FakeBroker:
    def __init__(self, fail_on: set[str] | None = None):
        self.cancelled: list[str] = []
        self.fail_on = fail_on or set()

    def cancel_order(self, order_id) -> None:
        key = str(order_id)
        if key in self.fail_on:
            raise RuntimeError(f"429 rate limit en {key[:8]}")
        self.cancelled.append(key)


def _resting_blueprint(ticker: str, *, with_order: bool = True) -> TradeBlueprint:
    make_company(ticker)
    make_prices(ticker, 10.0)
    make_anchor(ticker, 20.0)
    outcome = make_verdict(ticker, "STRONG_BUY")
    bp = TradeBlueprint.objects.create(
        outcome=outcome,
        atr_value=D("0.5000"),
        atr_period=14,
        atr_multiple=D("2.00"),
        entry_price=D("9.5000"),
        fair_value_price=D("20.0000"),
        equity_value=D("10000"),
        risk_pct=D("1.50"),
        sl_price=D("8.5000"),
        stop_distance=D("1.0000"),
        tp_price=D("11.0000"),
        shares=100,
        capital_at_risk=D("100.00"),
        position_value=D("950.00"),
        limit_price=D("9.5000"),
        entry_tif=TradeBlueprint.TIF.GTC,
        oco_tif=TradeBlueprint.TIF.GTC,
        status=TradeBlueprint.Status.RESTING,
        order_status=TradeBlueprint.OrderStatus.PLACED,
        broker_order_id=uuid.uuid5(uuid.NAMESPACE_DNS, f"purge-test-{ticker}")
        if with_order
        else None,
    )
    return bp


def test_purge_cancels_resting_at_broker_and_locally(capsys) -> None:
    """Decreto: RESTING imposible → cancel en Alpaca + CANCELLED local + evento."""
    bp = _resting_blueprint("PRGA")
    fake = _FakeBroker()
    with patch("apps.tactics.services.purge.AlpacaService", return_value=fake):
        call_command("purge_resting_traps")

    assert fake.cancelled == [str(bp.broker_order_id)]
    bp.refresh_from_db()
    assert bp.order_status == TradeBlueprint.OrderStatus.CANCELLED
    assert bp.status == TradeBlueprint.Status.RESTING  # la fila conserva su clase
    out = capsys.readouterr().out
    assert "canceladas=1" in out
    assert SystemEvent.objects.filter(
        kind=SystemEvent.Kind.TACTICS, message__icontains="Purga del cementerio"
    ).exists()


def test_purge_is_idempotent_and_tolerates_404(capsys) -> None:
    """Re-run sobre cementerio ya purgado: cero acción, cero error (404)."""
    bp = _resting_blueprint("PRGB")
    fake = _FakeBroker()

    class _GoneBroker(_FakeBroker):
        def cancel_order(self, order_id) -> None:
            # la forma real del 404: APIError de la SDK (body JSON como string,
            # exactamente como la construye el cliente con la respuesta HTTP)
            raise APIError('{"code": 404, "message": "order not found"}')

    with patch("apps.tactics.services.purge.AlpacaService", return_value=_GoneBroker()):
        call_command("purge_resting_traps")
    bp.refresh_from_db()
    assert bp.order_status == TradeBlueprint.OrderStatus.CANCELLED

    with patch("apps.tactics.services.purge.AlpacaService", return_value=fake):
        call_command("purge_resting_traps")
    assert fake.cancelled == []  # nada que cancelar: idempotente
    out = capsys.readouterr().out
    assert "canceladas=0" in out


def test_purge_never_touches_live_intentions(capsys) -> None:
    """El DT DAY colocado (complejo con la ley nueva) y las FILLED sobreviven."""
    live = _resting_blueprint("PRLV")
    live.status = TradeBlueprint.Status.GENERATED  # intención viva del día
    live.save(update_fields=["status", "updated_at"])
    filled = _resting_blueprint("PRFL")
    filled.order_status = TradeBlueprint.OrderStatus.FILLED
    filled.save(update_fields=["order_status", "updated_at"])

    fake = _FakeBroker()
    with patch("apps.tactics.services.purge.AlpacaService", return_value=fake):
        call_command("purge_resting_traps")

    assert fake.cancelled == []
    live.refresh_from_db()
    filled.refresh_from_db()
    assert live.order_status == TradeBlueprint.OrderStatus.PLACED
    assert filled.order_status == TradeBlueprint.OrderStatus.FILLED
    out = capsys.readouterr().out
    assert "canceladas=0" in out


def test_purge_without_broker_order_still_marks_locally(capsys) -> None:
    """RESTING sin broker_order_id (intención jamás emitida): CANCELLED local
    sin llamada al broker."""
    bp = _resting_blueprint("PRNO", with_order=False)
    fake = _FakeBroker()
    with patch("apps.tactics.services.purge.AlpacaService", return_value=fake):
        call_command("purge_resting_traps")

    assert fake.cancelled == []
    bp.refresh_from_db()
    assert bp.order_status == TradeBlueprint.OrderStatus.CANCELLED


def test_purge_aborts_loud_on_429() -> None:
    """Doctrina anti-429: el broker estrangula → el comando muere en voz alta
    (re-run idempotente lo reanuda), jamás traga el fallo."""
    _resting_blueprint("PRRT")
    doomed = str(uuid.uuid5(uuid.NAMESPACE_DNS, "purge-test-PRRT"))
    with (
        patch(
            "apps.tactics.services.purge.AlpacaService",
            return_value=_FakeBroker({doomed}),
        ),
        pytest.raises(RuntimeError, match="429"),
    ):
        call_command("purge_resting_traps")


def test_purge_isolates_partial_failure_and_continues(capsys) -> None:
    """Aislamiento L3-1 real: el 2º cancel falla (no-404) → esa póliza queda
    PLACED (jamás marcada local lo vivo en el broker), las demás se purgan
    y el evento refleja SOLO esta corrida."""
    _resting_blueprint("PRA1")
    _resting_blueprint("PRA2")
    _resting_blueprint("PRA3")

    class _FlakyBroker(_FakeBroker):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def cancel_order(self, order_id) -> None:
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("502 broker sangrando")
            self.cancelled.append(str(order_id))

    fake = _FlakyBroker()
    with patch("apps.tactics.services.purge.AlpacaService", return_value=fake):
        call_command("purge_resting_traps")

    assert fake.calls == 3  # el fallo no cortó la corrida
    assert len(fake.cancelled) == 2
    from apps.tactics.models import TradeBlueprint

    statuses = [
        bp.order_status
        for bp in TradeBlueprint.objects.filter(
            outcome__verdict__company__ticker__in=["PRA1", "PRA3"]
        )
    ]
    assert statuses == [TradeBlueprint.OrderStatus.CANCELLED] * 2
    skipped = TradeBlueprint.objects.get(outcome__verdict__company__ticker="PRA2")
    assert skipped.order_status == TradeBlueprint.OrderStatus.PLACED  # jamás marcado lo vivo
    out = capsys.readouterr().out
    assert "canceladas=2" in out
    event = SystemEvent.objects.filter(message__icontains="Purga del cementerio").get()
    assert "PRA1" in event.message
    assert "PRA3" in event.message
    assert "PRA2" not in event.message
    assert event.payload["skipped"] == 1


def test_purge_rerun_without_cancellations_stays_silent(capsys) -> None:
    """Sello de higiene (L1): re-run sobre cementerio ya purgado → cero
    evento nuevo. La telemetría falsa (Purga: 0 órdenes) no existe."""
    before = SystemEvent.objects.filter(message__icontains="Purga del cementerio").count()
    with patch("apps.tactics.services.purge.AlpacaService", return_value=_FakeBroker()):
        call_command("purge_resting_traps")
    out = capsys.readouterr().out
    assert "canceladas=0" in out
    after = SystemEvent.objects.filter(message__icontains="Purga del cementerio").count()
    assert after == before
