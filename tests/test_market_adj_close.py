"""El precio ajustado se persiste y se prefiere para retornos."""

from __future__ import annotations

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
