"""PANORAMA v2 (Fase 61): compositor read-only del panel de mando."""

from __future__ import annotations

import datetime as dt

import pytest
from django.test import Client
from django.utils import timezone

from apps.core.models import IngestionRun, SystemEvent
from apps.core.services.panorama import build_panorama
from apps.filings.models import Company
from apps.fundamentals.models import ValuationFact

pytestmark = pytest.mark.django_db


def _event(kind: str = "discovery_cycle", message: str = "ciclo ok") -> SystemEvent:
    return SystemEvent.objects.create(kind=kind, message=message)


@pytest.fixture(autouse=True)
def _purge_cycle_rows(db):
    """Los threads async de test_discovery_cycle commitean fuera de la tx:
    sus filas sobreviven al rollback y ensucian el feed. Purga preventiva."""
    SystemEvent.objects.filter(kind=SystemEvent.Kind.DISCOVERY_CYCLE).delete()


def test_panorama_keys() -> None:
    payload = build_panorama()
    assert set(payload) == {"report", "calendar", "events", "anchors", "runs_7d", "blocks"}
    assert set(payload["calendar"]) == {"dividends", "filings"}
    assert len(payload["runs_7d"]) == 7


def test_blocks_shape() -> None:
    from apps.filings.models import IngestionBlock

    IngestionBlock.objects.create(ticker="AAA", reason="SEC_VACIO")
    IngestionBlock.objects.create(ticker="BBB", reason="SEC_VACIO")
    IngestionBlock.objects.create(ticker="CCC", reason="NOT_FOUND")
    blocks = build_panorama()["blocks"]
    assert blocks["total"] == 3
    assert blocks["rows"][0] == {"reason": "SEC_VACIO", "count": 2, "pct": 100.0}
    assert blocks["rows"][1] == {"reason": "NOT_FOUND", "count": 1, "pct": 50.0}


def test_blocks_empty_is_quiet() -> None:
    assert build_panorama()["blocks"] == {"total": 0, "rows": []}


def test_event_feed_shape_and_order() -> None:
    _event("discovery_cycle", "ciclo A")
    _event("restatement", "restatement B")
    feed = build_panorama()["events"]
    assert [e["kind"] for e in feed] == ["restatement", "discovery_cycle"]
    assert feed[0]["message"] == "restatement B"
    assert "ticker" in feed[0]
    assert "at" in feed[0]


def test_anchor_health_counts() -> None:
    company = Company.objects.create(ticker="AHCO")
    ValuationFact.objects.create(
        company=company, period_end=dt.date(2025, 12, 31), model_used="dcf"
    )
    ValuationFact.objects.create(
        company=company, period_end=dt.date(2024, 12, 31), model_used="DATA_CORRUPTED"
    )
    health = build_panorama()["anchors"]
    assert health == {"total": 2, "healthy": 1, "corrupted": 1, "healthy_pct": 50.0}


def test_anchor_health_empty_is_quiet() -> None:
    assert build_panorama()["anchors"] == {
        "total": 0,
        "healthy": 0,
        "corrupted": 0,
        "healthy_pct": None,
    }


def test_runs_by_day_buckets() -> None:
    now = timezone.now()
    IngestionRun.objects.create(ticker="AAPL", ok_steps=4, total_steps=4)
    IngestionRun.objects.create(ticker="BAD", ok_steps=2, total_steps=4, corrupt_rejections=1)
    runs = build_panorama()["runs_7d"]
    today = next(r for r in runs if r["day"] == timezone.localdate().isoformat())
    assert today == {
        "day": now.date().isoformat(),
        "ok": 1,
        "failed": 1,
        "corrupt": 1,
    }


def test_dashboard_renders_panorama_v2(client: Client, admin_user) -> None:
    from apps.portfolio.models import Position

    company = Company.objects.create(ticker="PNLCO")
    Position.objects.create(
        company=company,
        average_buy_price="100",
        shares="10",
        entry_date="2026-01-15",
    )
    _event("discovery_cycle", "ciclo de descubrimiento drill")
    client.force_login(admin_user)
    content = client.get("/admin/dashboard/").content.decode()
    assert "System Event Log" in content
    assert "ciclo de descubrimiento drill" in content
    assert "Salud de Anclas" in content
    assert "JOYAS DEL SWEEP" in content
    assert "CALENDARIO // 14D" in content
    assert "CARTERA // DISTRIBUCIÓN" in content
    assert "pano-stack" in content
    assert "PNLCO" in content
    assert "P/L // LATENTE" in content
    assert "pl-zero" in content
    assert "pl-fill" in content
    assert "EMBUDO // BLOQUEOS" in content
    # Jerarquía de cuadros: vivos con dots, paneles de dato con LED de estado
    assert content.count("nerv-panel__dots") == 3
    assert 'data-state="ok"' in content  # test DB: sin bloqueos y funnel vacío
    assert "nerv-led" in content
