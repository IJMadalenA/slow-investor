"""Tests del almacén de veredictos (Fase 36: memoria del Tribunal)."""

from __future__ import annotations

import pytest

from apps.filings.models import Company
from apps.supply_chain.services.tribunal import TribunalResult
from apps.supply_chain.services.verdict_store import (
    latest_verdict,
    record_verdict,
    verdict_history,
)


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="MSFT", name="Microsoft Corporation")


def _result(ticker: str = "MSFT", verdict: str = "BUY") -> TribunalResult:
    return TribunalResult(
        ticker=ticker,
        quant="informe cuant",
        supply="informe supply",
        geopolitical="informe geo",
        devil="informe devil",
        verdict=verdict,
        rationale=f"sentencia {verdict}",
        model="deepseek/deepseek-v4-flash",
    )


@pytest.mark.django_db
def test_record_verdict_persists_full_reports(company: Company) -> None:
    row = record_verdict(_result(), source="hunt")
    assert row is not None
    assert row.company.ticker == company.ticker
    assert row.source == "hunt"
    assert row.verdict == "BUY"
    assert row.quant_report == "informe cuant"
    assert row.supply_report == "informe supply"
    assert row.geopolitical_report == "informe geo"
    assert row.devil_report == "informe devil"
    assert row.model == "deepseek/deepseek-v4-flash"
    assert float(row.estimated_cost) > 0


@pytest.mark.django_db
def test_record_verdict_never_raises_on_db_failure(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("db caída")

    monkeypatch.setattr("apps.supply_chain.models.TribunalVerdict.objects.create", boom)
    assert record_verdict(_result(), source="hunt") is None  # no lanza


@pytest.mark.django_db
def test_latest_and_history_ordered_desc(company: Company) -> None:
    record_verdict(_result(verdict="BUY"), source="hunt")
    record_verdict(_result(verdict="SELL"), source="monitor")
    record_verdict(_result(verdict="TOXIC"), source="evaluate")

    rows = verdict_history("msft")  # case-insensitive
    assert [r.verdict for r in rows] == ["TOXIC", "SELL", "BUY"]
    last = latest_verdict("MSFT")
    assert last is not None
    assert last.verdict == "TOXIC"


@pytest.mark.django_db
def test_latest_returns_none_without_history(db) -> None:
    Company.objects.create(ticker="ORPHAN")
    assert latest_verdict("orphan") is None
    assert verdict_history("ORPHAN") == []


@pytest.mark.django_db
def test_unknown_ticker_creates_company() -> None:
    row = record_verdict(_result(ticker="NEWCO"), source="calibrate")
    assert row is not None
    assert Company.objects.filter(ticker="NEWCO").exists()
