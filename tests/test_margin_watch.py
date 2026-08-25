"""Tests del Vigilante de margen (Fase 49: umbrales vs fair value)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.test import Client
from django.utils import timezone as dj_timezone

from apps.core.models import MarginAlert
from apps.core.services.margin_watch import (
    _week_start,
    build_watchlist,
    latest_verdicts_since,
    run_margin_watch,
)
from apps.filings.models import Company, InsiderTransaction  # noqa: F401
from apps.fundamentals.models import Statement
from apps.market.models import DailyPrice
from apps.portfolio.models import Position
from apps.supply_chain.models import TribunalVerdict


@pytest.fixture(autouse=True)
def _isolated_cache():
    """Las medianas viven 24h en cache LocMem: limpiar entre tests."""
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def telegram_capture(monkeypatch) -> list[str]:
    sent: list[str] = []
    import apps.core.services.alerts as alerts_mod

    monkeypatch.setattr(alerts_mod, "send_telegram_alert", lambda text: sent.append(text) or True)
    return sent


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(
        ticker="KO", name="Coca-Cola", cik="0000021344", sic="2080", exchange="NYSE"
    )


def _seed_peers() -> None:
    """9 pares SIC 2080 con múltiplos exactos: PE 10-18, EV/EBITDA 5-13, yield 4-12%."""
    million = 1_000_000
    for i in range(9):
        peer = Company.objects.create(ticker=f"PEER{i}", cik=f"00000{i:05d}", sic="2080")
        DailyPrice.objects.create(company=peer, trade_date=date.today(), close=100.0)
        Statement.objects.create(
            company=peer,
            statement_type="income",
            period_end="2025-12-31",
            fiscal_period="FY",
            data={
                "diluted_eps": 100 / (10 + i),
                "total_operating_income": 100 * million / (5 + i),
                "weighted_ave_diluted_shares_os": 10 * million,
            },
        )
        Statement.objects.create(
            company=peer,
            statement_type="balance",
            period_end="2025-12-31",
            fiscal_period="FY",
            data={"total_liabilities": 100 * million, "cash_and_equivalents": 100 * million},
        )
        Statement.objects.create(
            company=peer,
            statement_type="cash",
            period_end="2025-12-31",
            fiscal_period="FY",
            data={
                "net_cash_from_operating_activities": 10 * million * (4 + i) + 20 * million,
                "purchase_of_plant_property_and_equipment": 20 * million,
            },
        )


def _seed_fundamentals(
    company: Company,
    *,
    price: float,
    eps: float = 2.5,
    op_income_millions: float = 50.0,
    net_debt_millions: float = 50.0,
    fcf_millions: float = 40.0,
    shares_millions: float = 10.0,
) -> None:
    """Fundamentales del vigilado sobre el sector sintético de los 9 pares."""
    M = 1_000_000  # noqa: N806 - notación financiera de millones
    DailyPrice.objects.create(company=company, trade_date=date.today(), close=price)
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={
            "diluted_eps": eps,
            "total_operating_income": op_income_millions * M,
            "weighted_ave_diluted_shares_os": shares_millions * M,
        },
    )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={
            "total_liabilities": net_debt_millions * M + 100 * M,
            "cash_and_equivalents": 100 * M,
        },
    )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={
            "net_cash_from_operating_activities": fcf_millions * M + 5 * M,
            "purchase_of_plant_property_and_equipment": 5 * M,
        },
    )


def _verdict(company: Company, verdict: str, *, days_ago: int = 10) -> None:
    row = TribunalVerdict.objects.create(
        company=company,
        source="hunt",
        verdict=verdict,
        rationale="r",
        model="deepseek/deepseek-v4-flash",
    )
    TribunalVerdict.objects.filter(pk=row.pk).update(
        created_at=dj_timezone.now() - timedelta(days=days_ago)
    )


def test_week_start_is_monday() -> None:
    assert _week_start(date(2026, 8, 26)).weekday() == 0  # miércoles → lunes 24


@pytest.mark.django_db
def test_watchlist_unions_three_sources(company: Company, tmp_path, monkeypatch) -> None:
    from apps.core.services import margin_watch as mod

    watch_file = tmp_path / "watchlist.json"
    watch_file.write_text('{"tickers": ["MANUAL"]}')
    monkeypatch.setattr(mod, "WATCHLIST_PATH", watch_file)

    Position.objects.create(
        company=company,
        average_buy_price=50,
        shares=10,
        entry_date=dj_timezone.now().date(),
    )  # posición ACTIVE → KO entra
    _verdict(company, "SELL", days_ago=5)  # veredicto reciente NO-BUY: no añade

    watched = build_watchlist()
    assert "MANUAL" in watched
    assert "KO" in watched


@pytest.mark.django_db
def test_watchlist_missing_file_tolerated(monkeypatch) -> None:
    from pathlib import Path

    from apps.core.services import margin_watch as mod

    monkeypatch.setattr(mod, "WATCHLIST_PATH", Path("/no/existe/watchlist.json"))
    assert build_watchlist() == set()


@pytest.mark.django_db
def test_cheap_alert_created_and_antispam_same_week(company: Company, telegram_capture) -> None:
    """Upside ≥25% con veredicto BUY reciente → alerta; re-corrida no re-alerta."""
    _seed_peers()
    # Anclas: P/E 2.5x14=35 · EV (50x9-50)/10=40 · FCF (40/10)/0.08=50 → justo 40.
    _seed_fundamentals(company, price=30.0)  # barata: upside alto
    _verdict(company, "BUY", days_ago=5)

    first = run_margin_watch()
    assert first["payload"]["evaluated"] == 1
    assert first["payload"]["alerts"][0]["kind"] == "cheap"
    assert first["alerted"] is True
    assert "💎 KO [cheap]" in first["message"]

    # Anti-spam semanal: segunda corrida misma semana → sin nuevas alertas.
    second = run_margin_watch()
    assert second["payload"]["alerts"] == []
    assert second["alerted"] is False
    assert len(telegram_capture) == 1


@pytest.mark.django_db
def test_overpaid_requires_active_position(company: Company) -> None:
    """Upside muy negativo SIN posición → sin alerta; CON posición → overpaid."""
    _seed_peers()
    _seed_fundamentals(company, price=200.0)  # carísima vs ancla 40
    _verdict(company, "BUY", days_ago=5)

    quiet = run_margin_watch()
    assert quiet["payload"]["alerts"] == []

    Position.objects.create(
        company=company,
        average_buy_price=100,
        shares=10,
        entry_date=dj_timezone.now().date(),
    )
    MarginAlert.objects.all().delete()  # limpiar posible cheap previa de la semana
    warned = run_margin_watch()
    kinds = {a["kind"] for a in warned["payload"]["alerts"]}
    assert kinds == {"overpaid"}


@pytest.mark.django_db
def test_within_thresholds_no_alert(company: Company, telegram_capture) -> None:
    _seed_peers()
    _seed_fundamentals(company, price=42.0)  # -4.8%: entre umbrales
    _verdict(company, "BUY", days_ago=5)
    result = run_margin_watch()
    assert result["payload"]["alerts"] == []
    assert result["alerted"] is False
    assert telegram_capture == []


@pytest.mark.django_db
def test_missing_data_counts_as_skipped(company: Company) -> None:
    _verdict(company, "BUY", days_ago=5)
    # Watchlist manual vacía + sin precios: solo el veredicto mete a KO, sin datos.
    result = run_margin_watch()
    assert result["payload"]["skipped_no_data"] >= 1
    assert result["payload"]["evaluated"] == 0


@pytest.mark.django_db
def test_latest_verdicts_since_last_wins(company: Company) -> None:
    """F49: BUY antiguo dentro de ventana no tapa al SELL más reciente."""
    _verdict(company, "BUY", days_ago=20)
    _verdict(company, "SELL", days_ago=2)
    rows = latest_verdicts_since(dj_timezone.now() - timedelta(days=30))
    assert rows == [{"ticker": "KO", "verdict": "SELL"}]


@pytest.mark.django_db
def test_margin_endpoint(company: Company, monkeypatch) -> None:
    client = Client()
    response = client.post("/api/v1/margin/check")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"payload", "message", "alerted"}
