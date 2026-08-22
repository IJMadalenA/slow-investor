"""Tests del panel de salud de ingesta (Fase 37.3)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone

from apps.core.models import IngestionRun
from apps.core.services.ingestion_telemetry import build_report
from apps.filings.models import Company, IngestionBlock
from apps.fundamentals.models import Statement


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="MSFT", name="Microsoft Corporation")


def _run(ticker: str, ok: int, total: int = 6, corrupt: int = 0) -> IngestionRun:
    return IngestionRun.objects.create(
        ticker=ticker, ok_steps=ok, total_steps=total, corrupt_rejections=corrupt
    )


@pytest.mark.django_db
def test_empty_db_reports_zeros() -> None:
    report = build_report()
    assert report["blocks_total"] == 0
    assert report["blocks_by_reason"] == []
    for window in ("last_24h", "last_7d"):
        assert report[window] == {
            "runs": 0,
            "successful_runs": 0,
            "failed_runs": 0,
            "corrupt_rejections": 0,
            "statements_created": 0,
        }


@pytest.mark.django_db
def test_report_aggregates_ledger_and_windows() -> None:
    company = Company.objects.create(ticker="QQQ")
    IngestionBlock.objects.create(ticker="QQQ", reason="NOT_FOUND")
    IngestionBlock.objects.create(ticker="GBAB", reason="SEC_VACIO")
    IngestionBlock.objects.create(ticker="DB", reason="SEC_VACIO")

    _run("GOOD", ok=6)
    _run("ROTO", ok=4, corrupt=1)
    viejo = _run("VIEJO", ok=6)
    IngestionRun.objects.filter(pk=viejo.pk).update(created_at=timezone.now() - timedelta(days=3))

    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end="2025-09-28",
        fiscal_period="FY",
        data={"total_revenue": 1.0},
    )

    report = build_report()
    assert report["blocks_total"] == 3
    assert report["blocks_by_reason"][0] == {"reason": "SEC_VACIO", "count": 2}

    assert report["last_24h"] == {
        "runs": 2,
        "successful_runs": 1,
        "failed_runs": 1,
        "corrupt_rejections": 1,
        "statements_created": 1,
    }
    assert report["last_7d"]["runs"] == 3
    assert report["last_7d"]["successful_runs"] == 2


@pytest.mark.django_db
def test_health_endpoint_shape(company: Company) -> None:
    IngestionBlock.objects.create(ticker="QQQ", reason="NOT_FOUND")
    _run("QQQ", ok=6)

    response = Client().get("/api/v1/health/ingestion")
    assert response.status_code == 200
    body = response.json()
    assert body["blocks_total"] == 1
    assert body["blocks_by_reason"] == [{"reason": "NOT_FOUND", "count": 1}]
    assert body["last_24h"]["runs"] == 1
    assert body["last_24h"]["successful_runs"] == 1
    assert set(body.keys()) == {"blocks_total", "blocks_by_reason", "last_24h", "last_7d"}
