"""El precio ajustado se persiste y se prefiere para retornos."""

from __future__ import annotations

from datetime import date

import pytest

from apps.market.models import DailyPrice
from apps.market.services.prices import ingest_prices


@pytest.mark.django_db
def test_ingest_persists_adj_close() -> None:
    def fetcher():
        return [
            {
                "date": "2026-11-10",
                "open": 100,
                "high": 101,
                "low": 99,
                "close": 100,
                "adj_close": 99.5,
                "volume": 1000,
            },
        ]

    created, _ = ingest_prices("ADJ", fetcher=fetcher)
    assert created == 1
    row = DailyPrice.objects.get(company__ticker="ADJ")
    assert row.adj_close == pytest.approx(99.5)


@pytest.mark.django_db
def test_partial_ingest_preserves_existing_adj_close() -> None:
    def first():
        return [
            {
                "date": "2026-11-10",
                "open": 100,
                "high": 101,
                "low": 99,
                "close": 100,
                "adj_close": 99.5,
                "volume": 1000,
            }
        ]

    def partial():
        return [
            {
                "date": "2026-11-10",
                "open": None,
                "high": None,
                "low": None,
                "close": 101,
                "adj_close": None,
                "volume": 2000,
            }
        ]

    ingest_prices("KEEP", start_date=date(2026, 11, 1), fetcher=first)
    ingest_prices("KEEP", start_date=date(2026, 11, 2), fetcher=partial)
    row = DailyPrice.objects.get(company__ticker="KEEP")
    assert row.close == pytest.approx(101)
    assert row.adj_close == pytest.approx(99.5)
    assert row.open == pytest.approx(100)
    assert row.volume == 2000
