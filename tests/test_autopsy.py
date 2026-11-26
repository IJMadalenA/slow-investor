"""Autopsia de cierres (Fase diagnóstico 2026-10-19): MAE/MFE + clasificación
del SL con doble ventana contrafactual (10/20 sesiones). Fechas RELATIVAS."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.portfolio.models import Position
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.tactics.models import TradeAutopsy, TradeBlueprint
from apps.tactics.services import autopsy as mod


def _company(ticker: str = "AUTC") -> Company:
    return Company.objects.create(ticker=ticker, name=f"{ticker} Corp", sic="3674")


def _closed_position(
    company: Company, *, entry: float = 100.0, days_ago: int = 30, days_held: int = 10
) -> Position:
    pos = Position.objects.create(
        company=company,
        average_buy_price=Decimal(f"{entry:.4f}"),
        shares=Decimal("10.0000"),
        entry_date=timezone.now().date() - timedelta(days=days_ago),
    )
    Position.objects.filter(id=pos.id).update(status=Position.Status.CLOSED)
    pos.refresh_from_db()
    return pos


def _sl_blueprint(
    position: Position,
    *,
    entry: float = 100.0,
    sl: float = 95.0,
    tp: float = 110.0,
    days_ago: int = 20,
) -> TradeBlueprint:
    outcome = VerdictOutcome.objects.create(
        verdict=TribunalVerdict.objects.create(
            company=position.company, source="evaluate", verdict="BUY", rationale="r", model="m"
        )
    )
    bp = TradeBlueprint.objects.create(
        outcome=outcome,
        atr_value=Decimal("2.5000"),
        atr_period=14,
        atr_multiple=Decimal("2.00"),
        entry_price=Decimal(f"{entry:.4f}"),
        fair_value_price=Decimal("120.0000"),
        equity_value=Decimal("10000.00"),
        risk_pct=Decimal("1.00"),
        sl_price=Decimal(f"{sl:.4f}"),
        stop_distance=Decimal(f"{abs(entry - sl):.4f}"),
        tp_price=Decimal(f"{tp:.4f}"),
        shares=10,
        capital_at_risk=Decimal("50.00"),
        position_value=Decimal("1000.00"),
        limit_price=Decimal(f"{entry:.4f}"),
        oco_spec={},
        position=position,
        exit_kind="SL",
        exit_price=Decimal(f"{sl:.4f}"),
        oco_resolved_at=timezone.now() - timedelta(days=days_ago),
    )
    return bp


def _series(company: Company, closes: list[float], *, start_days_ago: int) -> None:
    """Serie OHLC de closes (high/low = close ± 0.5%) en fechas relativas."""
    today = timezone.now().date()
    rows = []
    for i, close in enumerate(closes):
        d = today - timedelta(days=start_days_ago - i)
        rows.append(
            DailyPrice(
                company=company,
                trade_date=d,
                open=close,
                high=close * 1.005,
                low=close * 0.995,
                close=close,
                volume=1000,
            )
        )
    DailyPrice.objects.bulk_create(rows)


@pytest.mark.django_db
def test_autopsy_stop_estrecho() -> None:
    """Toca SL (95) y en 10 sesiones alcanza +10% sobre la entrada → stop_estrecho."""
    company = _company("AUS1")
    # trayectoria: sube a 98, cae al SL el día de salida, y tras el toque sube a 112
    _series(company, [98.0, 95.0], start_days_ago=21)  # incluye el día del toque (hace 20d)
    _series(
        company,
        [
            94.0,
            105.0,
            112.0,
            113.0,
            114.0,
            115.0,
            116.0,
            117.0,
            118.0,
            119.0,
            120.0,
            121.0,
            122.0,
            123.0,
            124.0,
            125.0,
            126.0,
            127.0,
            128.0,
            129.0,
            130.0,
        ],
        start_days_ago=19,
    )
    pos = _closed_position(company, days_ago=30)
    _sl_blueprint(pos)

    autopsy = mod.classify_autopsy(pos)

    assert autopsy.classification == TradeAutopsy.Classification.STOP_ESTRECHO
    assert autopsy.windows["10"]["hit_target"] is True
    assert autopsy.mae_pct is not None
    assert autopsy.mae_pct < 0
    assert autopsy.mfe_pct is not None  # puede ser negativo: nunca fue favorable


@pytest.mark.django_db
def test_autopsy_correcto_evito_peor() -> None:
    """Tras el toque la caída supera 2x la distancia del stop → el SL salvó."""
    company = _company("AUC1")
    _series(company, [98.0, 95.0], start_days_ago=21)
    # tras el toque: cae hasta 84 (< SL 95 x 0.90 = 85.5 → 2x stop distance)
    _series(
        company,
        [
            94.0,
            90.0,
            86.0,
            84.0,
            83.0,
            82.0,
            81.0,
            80.0,
            79.0,
            78.0,
            77.0,
            76.0,
            75.0,
            74.0,
            73.0,
            72.0,
            71.0,
            70.0,
            69.0,
            68.0,
            67.0,
        ],
        start_days_ago=19,
    )
    pos = _closed_position(company, days_ago=30)
    _sl_blueprint(pos)

    autopsy = mod.classify_autopsy(pos)

    assert autopsy.classification == TradeAutopsy.Classification.CORRECTO


@pytest.mark.django_db
def test_autopsy_tesis_rota() -> None:
    """Tras el toque ni recupera objetivo ni cae 2x stop → la tesis estaba rota."""
    company = _company("AUT2")
    _series(company, [98.0, 95.0], start_days_ago=21)
    _series(
        company,
        [
            94.0,
            93.0,
            92.5,
            92.0,
            91.5,
            91.0,
            90.8,
            90.6,
            90.4,
            90.2,
            90.0,
            89.9,
            89.8,
            89.7,
            89.6,
            89.5,
            89.4,
            89.3,
            89.2,
            89.1,
            89.0,
        ],
        start_days_ago=19,
    )
    pos = _closed_position(company, days_ago=30)
    _sl_blueprint(pos)

    autopsy = mod.classify_autopsy(pos)

    assert autopsy.classification == TradeAutopsy.Classification.TESIS_ROTA


@pytest.mark.django_db
def test_autopsy_tp_exit_not_classified_as_sl() -> None:
    company = _company("AUT3")
    _series(company, [98.0, 110.5], start_days_ago=20)
    pos = _closed_position(company, days_ago=30)
    bp = _sl_blueprint(pos)
    TradeBlueprint.objects.filter(id=bp.id).update(exit_kind="TP", exit_price=Decimal("110.0000"))

    autopsy = mod.classify_autopsy(pos)

    assert autopsy.classification == TradeAutopsy.Classification.TP
    assert autopsy.windows == {}


@pytest.mark.django_db
def test_autopsy_without_blueprint() -> None:
    company = _company("AUT4")
    pos = _closed_position(company, days_ago=30)
    autopsy = mod.classify_autopsy(pos)
    assert autopsy.classification == TradeAutopsy.Classification.SIN_BLUEPRINT


@pytest.mark.django_db
def test_autopsy_partial_window_frozen_then_reclassified() -> None:
    """Auditoría: un SL cerrado hace 2 días tiene <20 sesiones post-toque —
    la clasificación sería prematura y el freeze la congelaría. Debe quedar
    SIN_DATOS y RE-CLASIFICARSE cuando la ventana madure."""
    company = _company("AUP1")
    _series(company, [98.0, 95.0], start_days_ago=21)
    _series(company, [94.0, 93.0], start_days_ago=19)  # solo 2 sesiones tras el toque
    pos = _closed_position(company, days_ago=30)
    _sl_blueprint(pos)

    first = mod.classify_autopsy(pos)
    assert first.classification == TradeAutopsy.Classification.SIN_DATOS
    assert first.windows == {}

    # madura la ventana: llegan las 20 sesiones (precio que cae → correcto)
    _series(
        company,
        [
            92.5,
            92.0,
            91.5,
            91.0,
            90.8,
            90.6,
            90.4,
            90.2,
            90.0,
            89.5,
            89.0,
            88.5,
            88.0,
            87.5,
            87.0,
            86.5,
            86.0,
            85.0,
        ],
        start_days_ago=17,
    )
    stats = mod.run_autopsies()  # re-procesa SIN_DATOS

    first.refresh_from_db()
    assert first.classification == TradeAutopsy.Classification.CORRECTO
    assert stats["autopsiadas"] == 1


@pytest.mark.django_db
def test_autopsy_without_blueprint_keeps_mae_null() -> None:
    """Auditoría: Position inyectada manualmente — updated_at NO es la fecha de
    cierre; calcular MAE/MFE sobre esa ventana inventa números. SIN_BLUEPRINT
    deja mae/mfe en NULL."""
    company = _company("AUP2")
    _series(company, [98.0, 95.0, 94.0], start_days_ago=30)
    pos = _closed_position(company, days_ago=30)

    autopsy = mod.classify_autopsy(pos)

    assert autopsy.classification == TradeAutopsy.Classification.SIN_BLUEPRINT
    assert autopsy.mae_pct is None
    assert autopsy.mfe_pct is None


@pytest.mark.django_db
def test_autopsy_idempotent() -> None:
    company = _company("AUT5")
    _series(company, [98.0, 95.0], start_days_ago=21)
    _series(
        company,
        [
            94.0,
            93.0,
            92.5,
            92.0,
            91.5,
            91.0,
            90.8,
            90.6,
            90.4,
            90.2,
            90.0,
            89.9,
            89.8,
            89.7,
            89.6,
            89.5,
            89.4,
            89.3,
            89.2,
            89.1,
            89.0,
        ],
        start_days_ago=19,
    )
    pos = _closed_position(company, days_ago=30)

    first = mod.classify_autopsy(pos)
    second = mod.classify_autopsy(pos)

    assert first.id == second.id
    assert TradeAutopsy.objects.count() == 1


@pytest.mark.django_db
def test_autopsy_command_idempotent(capsys) -> None:
    from django.core.management import call_command

    from apps.core.models import SystemEvent

    company = _company("AUT6")
    _series(company, [98.0, 95.0], start_days_ago=21)
    _series(
        company,
        [
            94.0,
            93.0,
            92.5,
            92.0,
            91.5,
            91.0,
            90.8,
            90.6,
            90.4,
            90.2,
            90.0,
            89.9,
            89.8,
            89.7,
            89.6,
            89.5,
            89.4,
            89.3,
            89.2,
            89.1,
            89.0,
        ],
        start_days_ago=19,
    )
    pos = _closed_position(company, days_ago=30)
    _sl_blueprint(pos)

    call_command("run_trade_autopsy", verbosity=0)
    call_command("run_trade_autopsy", verbosity=0)

    assert TradeAutopsy.objects.count() == 1
    assert SystemEvent.objects.filter(message__startswith="autopsia").count() == 2
    out = capsys.readouterr().out
    assert "autopsia de cierres" in out


@pytest.mark.django_db
def test_autopsy_trinquete_stop_en_ganancia_no_es_fallo() -> None:
    """El trinquete subió el SL sobre la entrada: la salida protegió ganancia,
    no cortó una pérdida. No cuenta como fallo de stop."""
    company = _company("AUTT")
    _series(company, [99.0, 100.5], start_days_ago=25)
    pos = _closed_position(company, days_ago=30)
    _sl_blueprint(pos, sl=101.0)

    autopsy = mod.classify_autopsy(pos)

    assert autopsy.classification == TradeAutopsy.Classification.TRINQUETE
    assert autopsy.mae_pct is not None
    assert autopsy.mfe_pct is not None
    assert autopsy.windows == {}


@pytest.mark.django_db
def test_autopsy_cronologia_caida_antes_del_rebote() -> None:
    """La caída de 2x el riesgo llega ANTES del rebote: el stop evitó daño
    mayor → correcto, aunque después el precio recupere +10%."""
    company = _company("AUCH")
    _series(company, [98.0, 95.0], start_days_ago=21)
    _series(
        company,
        [
            96.0,
            95.0,
            84.0,  # día 3: -2x riesgo bajo el stop (85) → caída primero
            86.0,
            90.0,
            100.0,
            108.0,
            112.0,  # día 8: rebote +10% (llega después)
            113.0,
            114.0,
            115.0,
            116.0,
            117.0,
            118.0,
            119.0,
            120.0,
            121.0,
            122.0,
            123.0,
            124.0,
        ],
        start_days_ago=19,
    )
    pos = _closed_position(company, days_ago=30)
    _sl_blueprint(pos)

    autopsy = mod.classify_autopsy(pos)

    assert autopsy.classification == TradeAutopsy.Classification.CORRECTO
    assert autopsy.windows["10"]["drop_index"] == 2
    assert autopsy.windows["10"]["hit_index"] == 7


@pytest.mark.django_db
def test_autopsy_rebuild_reclasifica_historico() -> None:
    """--rebuild aplica el criterio nuevo al histórico ya autopsiado."""
    from django.core.management import call_command

    company = _company("AURB")
    _series(company, [99.0, 100.5], start_days_ago=25)
    pos = _closed_position(company, days_ago=30)
    _sl_blueprint(pos, sl=101.0)
    first = mod.classify_autopsy(pos)
    assert first.classification == TradeAutopsy.Classification.TRINQUETE
    TradeAutopsy.objects.filter(id=first.id).update(
        classification=TradeAutopsy.Classification.TESIS_ROTA
    )

    call_command("run_trade_autopsy", rebuild=True, verbosity=0)

    autopsy = TradeAutopsy.objects.get(position=pos)
    assert autopsy.classification == TradeAutopsy.Classification.TRINQUETE
