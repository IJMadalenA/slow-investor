"""Tests del ledger de excomunión (Fase 37.2: bloqueo de defectos estructurales)."""

from __future__ import annotations

import pytest
from openbb_core.provider.utils.errors import EmptyDataError

from apps.core.services.client import UpstreamError
from apps.filings.models import IngestionBlock
from apps.filings.services.block_ledger import (
    NOT_FOUND,
    SEC_LABELS,
    SEC_VACIO,
    VALIDATION_FAILED,
    classify_failure,
)


def _chained(cause: BaseException) -> UpstreamError:
    """Simula el UpstreamError de fetch_cached con causa preservada."""
    exc = UpstreamError(f"fetch failed after 3 attempts: {cause}")
    exc.__cause__ = cause
    return exc


@pytest.mark.django_db
def test_classify_failure_maps_structural_causes() -> None:
    assert classify_failure(_chained(EmptyDataError("[Empty] -> no data"))) == SEC_VACIO
    exc = Exception("[Error] -> 2 validations error(s) [Data Model] SecIncomeStatement")
    assert classify_failure(exc) == VALIDATION_FAILED

    class ContentTypeError(Exception):
        pass  # B-4: clasificación por NOMBRE del tipo, no por substring

    assert classify_failure(ContentTypeError("mensaje sin 404 dentro")) == NOT_FOUND


@pytest.mark.django_db
def test_classify_failure_passes_transients_through() -> None:
    assert classify_failure(Exception("timeout of 30000ms exceeded")) is None
    rate = Exception("429 Too Many Requests")
    # 429 sin cadena estructural: None (nunca bloquear transitorios)
    assert classify_failure(rate) is None


@pytest.mark.django_db
def test_ensure_data_short_circuits_blocked_ticker_without_network(monkeypatch) -> None:
    from apps.core.services.pipeline import ensure_data

    IngestionBlock.objects.create(ticker="QQQ", reason=NOT_FOUND, detail="autopsia F37.1")
    called: list[str] = []
    monkeypatch.setattr(
        "apps.filings.services.ingestion.ingest_company", lambda t: called.append(t)
    )
    errors = ensure_data("qqq")  # case-insensitive
    assert errors == ["bloqueo estructural: NOT_FOUND"]
    assert called == []  # cero red


@pytest.mark.django_db
def test_ensure_data_records_block_on_structural_failure(monkeypatch) -> None:
    from apps.core.services.pipeline import ensure_data

    def sec_vacio(ticker, stype, *, period="annual"):
        raise _chained(EmptyDataError("[Empty] -> sin XBRL"))

    monkeypatch.setattr("apps.filings.services.ingestion.ingest_company", lambda t: None)
    monkeypatch.setattr("apps.fundamentals.services.statements.ingest_statements", sec_vacio)
    monkeypatch.setattr("apps.market.services.prices.ingest_prices", lambda t, **k: None)
    monkeypatch.setattr("apps.filings.services.document.get_latest_annual_context", lambda t: None)

    errors = ensure_data("GBAB")
    assert any("financials annual" in e for e in errors)
    row = IngestionBlock.objects.get(ticker="GBAB")
    assert row.reason == SEC_VACIO
    assert "financials annual" in row.detail


@pytest.mark.django_db
def test_price_failures_never_block() -> None:
    from apps.filings.services.block_ledger import classify_and_record as car

    assert car("AAPL", "prices", EmptyDataError("[Empty]")) is None
    assert not IngestionBlock.objects.filter(ticker="AAPL").exists()


def test_sec_labels_scope() -> None:
    assert frozenset({"filings", "financials annual", "10-K context"}) == SEC_LABELS
