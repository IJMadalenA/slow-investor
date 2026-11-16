"""Ramas de frontera de statements.py (F48: cobertura 100% del módulo)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

import apps.fundamentals.services.statements as svc
from apps.core.services.client import UpstreamError
from apps.fundamentals.services.statements import (
    _fetch_from_provider,
    _obb_fetch,
    ingest_statements,
    parse_period_end,
)


def test_parse_period_end_accepts_date_object() -> None:
    """period_ending ya parseado como date se devuelve tal cual."""
    assert parse_period_end({"period_ending": date(2024, 9, 28)}) == date(2024, 9, 28)


def test_fetch_from_provider_serializes_and_handles_none(monkeypatch) -> None:
    """Happy path serializa results; proveedor con results=None → lista vacía."""

    result = SimpleNamespace(results=[{"period_ending": "2024-09-28", "total_revenue": 1}])
    fake_fundamental = SimpleNamespace(
        income=lambda **kwargs: result,
        balance=lambda **kwargs: None,
        cash=lambda **kwargs: None,
    )
    monkeypatch.setattr(
        svc,
        "obb",
        SimpleNamespace(equity=SimpleNamespace(fundamental=fake_fundamental)),
    )

    items = _fetch_from_provider("AAPL", "income", "sec")
    assert items == [{"period_ending": "2024-09-28", "total_revenue": 1}]

    # Unhappy: proveedor sin resultados → [] sin lanzar.
    assert _fetch_from_provider("AAPL", "balance", "sec") == []


def test_obb_fetch_keeps_sec_data_when_fmp_unavailable(monkeypatch) -> None:
    """Unhappy: FMP caído (UpstreamError) → se conservan los datos SEC."""
    incomplete_sec = [
        {"period_ending": "2024-09-28", "total_revenue": 1000.0}  # sin net_income
    ]

    def fake_provider(symbol, statement_type, provider, *, period="annual"):
        if provider == "sec":
            return incomplete_sec
        raise UpstreamError("fmp 403")

    monkeypatch.setattr(svc, "_fetch_from_provider", fake_provider)

    items = _obb_fetch("AAPL", "income")
    assert items is incomplete_sec  # misma lista: SEC conservado sin crash


@pytest.mark.django_db
def test_ingest_skips_rows_without_valid_period_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unhappy: fila con fecha basura se salta; la válida se ingesta igual."""
    monkeypatch.setattr(
        svc,
        "fetch_statements",
        lambda ticker, st, *, ttl=3600, fetcher=None, period="annual": [
            {"period_ending": "not-a-date", "total_revenue": 1.0},
            {"period_ending": "2024-09-28", "total_revenue": 1000.0},
        ],
    )
    created, existing = ingest_statements("AAPL", "income")
    assert (created, existing) == (1, 0)


@pytest.mark.django_db
def test_ingest_sets_filed_date_from_first_filing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.filings.models import Company, Filing
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="FDATE")
    Filing.objects.create(
        company=company,
        accession_number="0001",
        form_type="10-Q",
        period_of_report=date(2024, 9, 28),
        filing_date=date(2024, 11, 1),
    )
    monkeypatch.setattr(
        svc,
        "fetch_statements",
        lambda ticker, st, *, ttl=3600, fetcher=None, period="annual": [
            {"period_ending": "2024-09-28", "total_revenue": 1000.0},
        ],
    )
    created, _ = ingest_statements("FDATE", "income")
    assert created == 1
    assert Statement.objects.get(company=company).filed_date == date(2024, 11, 1)
