"""Kronos shadow mode (auditoría 2026-10-19): telemetría de forecast, batch
idempotente, auto-evaluación y resiliencia con el engine caído. Sin torch:
el predictor se fakea. Fechas RELATIVAS."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone

from apps.filings.models import Company
from apps.market.models import DailyPrice, KronosForecast
from apps.market.services import kronos as mod


def _company(ticker: str = "KRON") -> Company:
    return Company.objects.create(ticker=ticker, name=f"{ticker} Corp", sic="3674")


def _bars(company: Company, days: int = 60, base: float = 100.0) -> None:
    today = timezone.now().date()
    rows = []
    for i in range(days, -1, -1):
        close = base * (1 + 0.001 * (days - i))
        rows.append(
            DailyPrice(
                company=company,
                trade_date=today - timedelta(days=i),
                open=close,
                high=close,
                low=close,
                close=close,
                volume=1000,
            )
        )
    DailyPrice.objects.bulk_create(rows)


def _fake_predict(paths_above: bool = True):
    def fake(ticker, bars, **kw):
        last = float(bars[-1]["close"])
        n = kw.get("pred_len", 20)
        step = 0.002 if paths_above else -0.002
        return [[last * (1 + step * (i + 1)) for i in range(n)] for _ in range(3)]

    return fake


@pytest.mark.django_db
def test_shadow_batch_persists_and_is_idempotent(monkeypatch) -> None:
    company = _company()
    _bars(company)
    monkeypatch.setattr(mod, "build_shadow_universe", lambda: ["KRON"])
    monkeypatch.setattr(mod, "kronos_predict", _fake_predict(True))

    first = mod.run_shadow_batch()
    second = mod.run_shadow_batch()

    assert first["done"] == 1
    assert second["done"] == 0
    assert second["skipped"] == 1
    assert KronosForecast.objects.count() == 1
    fc = KronosForecast.objects.get()
    assert fc.p_up_5d == 1.0  # paths al alza
    assert fc.p_up_20d == 1.0
    assert fc.expected_close_20d is not None


@pytest.mark.django_db
def test_shadow_batch_survives_engine_down(monkeypatch) -> None:
    company = _company("KRDN")
    _bars(company)
    monkeypatch.setattr(mod, "build_shadow_universe", lambda: ["KRDN"])

    def boom(ticker, bars, **kw):
        raise mod.KronosEngineError("engine caído")

    monkeypatch.setattr(mod, "kronos_predict", boom)

    stats = mod.run_shadow_batch()

    assert stats["failed"] == 1
    assert stats["done"] == 0
    assert stats["errors"]


@pytest.mark.django_db
def test_shadow_skips_insufficient_history(monkeypatch) -> None:
    company = _company("KRIN")
    _bars(company, days=5)  # < lookback/2
    monkeypatch.setattr(mod, "build_shadow_universe", lambda: ["KRIN"])
    monkeypatch.setattr(mod, "kronos_predict", _fake_predict(True))

    stats = mod.run_shadow_batch()

    assert stats["skipped"] == 1
    assert KronosForecast.objects.count() == 0


@pytest.mark.django_db
def test_evaluate_forecasts_measures_realized() -> None:
    company = _company("KREV")
    _bars(company, days=40)
    today = timezone.localtime().date()
    base_day = today - timedelta(days=12)
    base = DailyPrice.objects.filter(company=company, trade_date=base_day).first()
    fc = KronosForecast.objects.create(
        company=company,
        model="test",
        pred_len=20,
        lookback=400,
        generated_for="shadow",
        forecast_date=base_day,
        paths=[],
        base_date=base_day,
        base_close=float(base.close) if base else 100.0,
        p_up_5d=0.7,
        p_up_10d=0.7,
        p_up_20d=0.7,
    )

    stats = mod.evaluate_forecasts()

    assert stats["evaluated"] == 1
    fc.refresh_from_db()
    assert fc.realized_5d is not None
    assert fc.realized_10d is not None
    assert fc.realized_20d is None  # aún no madura
    assert fc.evaluated_at is not None


@pytest.mark.django_db
def test_accuracy_report(monkeypatch) -> None:
    company = _company("KRAC")
    _bars(company, days=40)
    today = timezone.localtime().date()
    KronosForecast.objects.create(
        company=company,
        model="test",
        forecast_date=today - timedelta(days=2),
        generated_for="shadow",
        p_up_10d=0.9,
        realized_10d=2.5,  # predijo arriba y subió → hit
        evaluated_at=timezone.now(),
    )
    KronosForecast.objects.create(
        company=company,
        model="test",
        forecast_date=today - timedelta(days=1),
        generated_for="shadow",
        p_up_10d=0.1,
        realized_10d=3.0,  # predijo abajo y subió → miss
        evaluated_at=timezone.now(),
    )

    report = mod.kronos_accuracy_report()

    assert report["by_horizon"]["10"]["n"] == 2
    assert report["by_horizon"]["10"]["hits"] == 1
    assert report["by_horizon"]["10"]["accuracy_pct"] == 50.0


@pytest.mark.django_db
def test_batch_endpoint_degrades_when_engine_down(monkeypatch) -> None:
    monkeypatch.setattr(mod, "build_shadow_universe", list)

    client = Client()
    response = client.post("/api/v1/kronos/forecast-batch")

    assert response.status_code == 200
    body = response.json()
    assert "shadow" in body
    assert "evaluated" in body


@pytest.mark.django_db
def test_backtest_perfect_predictor_accuracy_one(monkeypatch, capsys) -> None:
    """Fake que acierta siempre el signo → accuracy 100% en todos los horizontes."""
    from django.core.management import call_command

    company = _company("KBTP")
    _bars(company, days=460)  # > KRONOS_LOOKBACK + pred_len
    monkeypatch.setattr(
        "apps.market.management.commands.kronos_backtest.kronos_predict",
        lambda ticker, bars, **kw: [
            [float(bars[-1]["close"]) * (1 + 0.01 * (i + 1)) for i in range(kw["pred_len"])]
        ],
    )
    monkeypatch.setattr(
        "apps.market.management.commands.kronos_backtest.active_universe",
        lambda: {"tickers": ["KBTP"]},
    )

    call_command("kronos_backtest", windows=3, cap=5, verbosity=0)

    from apps.core.models import SystemEvent

    event = SystemEvent.objects.filter(message__startswith="kronos backtest").latest("created_at")
    assert event.payload["by_horizon"]["10"]["accuracy_pct"] == 100.0
    assert event.payload["evaluated"] == 3


@pytest.mark.django_db
def test_backtest_skips_short_history(monkeypatch) -> None:
    from django.core.management import call_command

    _company("KBTS")
    _bars(_company("KBTS2"), days=30)
    monkeypatch.setattr(
        "apps.market.management.commands.kronos_backtest.active_universe",
        lambda: {"tickers": ["KBTS", "KBTS2"]},
    )

    with pytest.raises(SystemExit):
        call_command("kronos_backtest", windows=2, cap=5, verbosity=0)


@pytest.mark.django_db
def test_backfill_prices_idempotent(monkeypatch) -> None:
    """Backfill usa el pipeline real con fetcher fake: 2 corridas, mismas filas."""
    from django.core.management import call_command

    from apps.core.models import SystemEvent

    _company("BFLL")
    calls: list[str] = []

    def fake_ingest(ticker, **kw):
        calls.append(ticker)
        return (0, 0)

    monkeypatch.setattr(
        "apps.market.management.commands.backfill_daily_prices.ingest_prices", fake_ingest
    )
    monkeypatch.setattr(
        "apps.market.management.commands.backfill_daily_prices.Company.objects",
        _FakeCompanies(["BFLL"]),
    )

    call_command("backfill_daily_prices", years=2, cap=5, verbosity=0)
    call_command("backfill_daily_prices", years=2, cap=5, verbosity=0)

    assert calls == ["BFLL", "BFLL"]
    assert SystemEvent.objects.filter(message__startswith="backfill precios").count() == 2


class _FakeQ(list):
    def exclude(self, *a, **kw):
        return self

    def order_by(self, *a, **kw):
        return self

    def values_list(self, *a, **kw):
        return self


class _FakeCompanies:
    """Stub del queryset con annotate (targeting por déficit de barras)."""

    def __init__(self, tickers):
        self._tickers = tickers

    def exclude(self, *a, **kw):
        return self

    def annotate(self, *a, **kw):
        return self

    def filter(self, *a, **kw):
        return self

    def order_by(self, *a, **kw):
        return self

    def values_list(self, *a, **kw):
        return _FakeQ(self._tickers)

    def __getitem__(self, item):
        return self  # el stub ignora el slicing: values_list sigue disponible
