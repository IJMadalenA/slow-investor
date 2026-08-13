"""Tests del sistema de portfolio (solo lectura).

Posiciones inyectadas directamente en la DB con fixtures — mismo patrón
que NocoDB usará en producción. Prueban la filtración de CLOSED.
"""

from datetime import date
from decimal import Decimal

import pytest

from apps.filings.models import Company
from apps.portfolio.models import Position


@pytest.fixture
def aapl(db) -> Company:
    return Company.objects.create(ticker="AAPL")


@pytest.fixture
def msft(db) -> Company:
    return Company.objects.create(ticker="MSFT")


@pytest.fixture
def positions(db, aapl, msft) -> None:
    Position.objects.create(
        company=aapl,
        average_buy_price=Decimal("150.2500"),
        shares=Decimal("10.0000"),
        entry_date=date(2025, 1, 15),
        status=Position.Status.ACTIVE,
    )
    Position.objects.create(
        company=aapl,
        average_buy_price=Decimal("142.5000"),
        shares=Decimal("5.5000"),
        entry_date=date(2025, 6, 20),
        status=Position.Status.ACTIVE,
    )
    Position.objects.create(
        company=aapl,
        average_buy_price=Decimal("120.0000"),
        shares=Decimal("3.0000"),
        entry_date=date(2024, 11, 1),
        status=Position.Status.CLOSED,
    )
    Position.objects.create(
        company=msft,
        average_buy_price=Decimal("380.0000"),
        shares=Decimal("2.0000"),
        entry_date=date(2025, 3, 10),
        status=Position.Status.ACTIVE,
    )


class TestPositionsList:
    def test_lists_only_active(self, client, positions) -> None:
        resp = client.get("/api/v1/portfolio/positions")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body) == 3
        assert all(p["status"] == "ACTIVE" for p in body)

    def test_ordered_by_entry_date_desc(self, client, positions) -> None:
        resp = client.get("/api/v1/portfolio/positions")
        body = resp.json()
        assert body[0]["entry_date"] == "2025-06-20"
        assert body[-1]["entry_date"] == "2025-01-15"

    def test_decimal_fields_exact(self, client, positions) -> None:
        resp = client.get("/api/v1/portfolio/positions")
        body = resp.json()
        latest = body[0]
        assert latest["average_buy_price"] == "142.5000"
        assert latest["shares"] == "5.5000"

    def test_empty_portfolio(self, client, db) -> None:
        resp = client.get("/api/v1/portfolio/positions")
        assert resp.status_code == 200
        assert resp.json() == []


class TestPositionDetail:
    def test_detail_returns_active_lots(self, client, positions) -> None:
        resp = client.get("/api/v1/portfolio/positions/aapl")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body) == 2
        assert all(p["ticker"] == "AAPL" for p in body)
        assert all(p["status"] == "ACTIVE" for p in body)

    def test_detail_excludes_closed(self, client, positions) -> None:
        resp = client.get("/api/v1/portfolio/positions/aapl")
        shares = {p["shares"] for p in resp.json()}
        assert shares == {"10.0000", "5.5000"}

    def test_detail_404_without_positions(self, client, aapl, db) -> None:
        resp = client.get("/api/v1/portfolio/positions/aapl")
        assert resp.status_code == 404

    def test_detail_404_unknown_ticker(self, client, positions) -> None:
        resp = client.get("/api/v1/portfolio/positions/xxxx")
        assert resp.status_code == 404

    def test_detail_422_invalid_ticker(self, client, positions) -> None:
        resp = client.get("/api/v1/portfolio/positions/this-ticker-is-way-too-long")
        assert resp.status_code == 422
