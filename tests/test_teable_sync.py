"""F54.quater — sync Teable → portfolio_position (integración por API REST).

Teable CE no monta BDs externas: la tabla 'Positions' del base 'Portfolio'
se importa vía su API REST con upsert determinista por (ticker, entry_date).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from django.test import Client

from apps.filings.models import Company
from apps.portfolio.models import Position
from apps.portfolio.services import teable_sync


def _company(ticker: str) -> Company:
    return Company.objects.create(ticker=ticker, name=f"{ticker} Corp", sector="Tech")


def _record(
    ticker: str,
    price: float,
    shares: float,
    entry: str = "2026-08-01",
    status: str = "ACTIVE",
) -> dict[str, Any]:
    return {
        "id": f"rec{ticker}",
        "fields": {
            "Ticker": ticker,
            "Average Buy Price": price,
            "Shares": shares,
            "Entry Date": entry,
            "Status": status,
        },
    }


@pytest.fixture
def configured(monkeypatch, settings) -> None:
    settings.TEABLE_API_URL = "http://teable:3000"
    settings.TEABLE_TABLE_ID = "tblTEST"
    settings.TEABLE_TOKEN = "tok-test"


class TestSync:
    @pytest.mark.django_db
    def test_creates_and_updates_deterministically(self, db, configured, monkeypatch) -> None:
        company = _company("AAPL")
        records = [_record("AAPL", 190.0, 10.0, entry="2026-08-01")]
        monkeypatch.setattr(teable_sync, "_fetch_records", lambda *a, **k: records)

        result = teable_sync.sync_positions_from_teable()
        assert result["ok"] is True
        assert result["created"] == 1
        row = Position.objects.get(company=company, entry_date=date(2026, 8, 1))
        assert row.average_buy_price == Decimal("190.0")
        assert row.status == Position.Status.ACTIVE

        # segunda pasada con datos cambiados (precio/size editados en Teable):
        # upsert actualiza, no duplica
        monkeypatch.setattr(
            teable_sync,
            "_fetch_records",
            lambda *a, **k: [_record("AAPL", 185.5, 12.0, entry="2026-08-01")],
        )
        result2 = teable_sync.sync_positions_from_teable()
        assert result2["updated"] == 1
        assert result2["created"] == 0
        row.refresh_from_db()
        assert row.average_buy_price == Decimal("185.5")
        assert row.shares == Decimal("12.0")

    @pytest.mark.django_db
    def test_closed_status_mapped(self, db, configured, monkeypatch) -> None:
        company = _company("CLOSE")
        monkeypatch.setattr(
            teable_sync,
            "_fetch_records",
            lambda *a, **k: [_record("CLOSE", 50.0, 5.0, status="CLOSED")],
        )
        teable_sync.sync_positions_from_teable()
        row = Position.objects.get(company=company)
        assert row.status == Position.Status.CLOSED

    @pytest.mark.django_db
    def test_entry_date_utc_converts_to_field_tz(self, db, configured, monkeypatch) -> None:
        # Teable devuelve ISO UTC: 2026-08-01 00:00 Madrid = 2026-07-31T22:00Z →
        # el día local es 2026-08-01, no el 31 (desfase real cazado end-to-end)
        company = _company("TZOK")
        records = [
            {
                "id": "recTZ",
                "fields": {
                    "Ticker": "TZOK",
                    "Average Buy Price": 100.0,
                    "Shares": 1.0,
                    "Entry Date": "2026-07-31T22:00:00.000Z",
                    "Status": "ACTIVE",
                },
            }
        ]
        monkeypatch.setattr(teable_sync, "_fetch_records", lambda *a, **k: records)
        teable_sync.sync_positions_from_teable()
        assert Position.objects.filter(company=company, entry_date=date(2026, 8, 1)).exists()

    @pytest.mark.django_db
    def test_skips_unknown_company_and_bad_rows(self, db, configured, monkeypatch) -> None:
        # ticker sin Company local, sin ticker, sin precio, sin fecha
        records = [
            _record("NOPE", 10.0, 1.0),
            {
                "id": "rec1",
                "fields": {"Average Buy Price": 10.0, "Shares": 1.0, "Entry Date": "2026-08-01"},
            },
            {"id": "rec2", "fields": {"Ticker": "AAPL", "Shares": 1.0, "Entry Date": "2026-08-01"}},
            {"id": "rec3", "fields": {"Ticker": "AAPL", "Average Buy Price": 10.0, "Shares": 1.0}},
        ]
        monkeypatch.setattr(teable_sync, "_fetch_records", lambda *a, **k: records)
        result = teable_sync.sync_positions_from_teable()
        assert result["ok"] is True
        assert result["skipped"] == 4
        assert Position.objects.count() == 0
        assert any("NOPE" in d for d in result["skipped_detail"])

    @pytest.mark.django_db
    def test_without_config_reports_error(self, db, settings) -> None:
        settings.TEABLE_TABLE_ID = ""
        settings.TEABLE_TOKEN = ""
        result = teable_sync.sync_positions_from_teable()
        assert result["ok"] is False
        assert "sin configurar" in result["error"]

    @pytest.mark.django_db
    def test_endpoint_post(self, client: Client, db, configured, monkeypatch) -> None:
        _company("AAPL")
        monkeypatch.setattr(
            teable_sync,
            "_fetch_records",
            lambda *a, **k: [_record("AAPL", 190.0, 10.0)],
        )
        response = client.post("/api/v1/portfolio/sync-teable")
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["created"] == 1
        assert Position.objects.count() == 1
