"""Tests del orquestador de ingesta ensure_data (Fase 35.2, blindaje de pipeline.py)."""

from __future__ import annotations

import pytest

from apps.core.services.pipeline import ensure_data


@pytest.fixture
def ingest_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Registra el orden de llamadas de los 4 servicios de ingesta."""
    calls: list[str] = []

    def ok(label: str):
        def fn(*args, **kwargs):
            calls.append(label)

        return fn

    monkeypatch.setattr("apps.filings.services.ingestion.ingest_company", ok("filings"))
    monkeypatch.setattr(
        "apps.fundamentals.services.statements.ingest_statements",
        lambda ticker, stype, *, period="annual": calls.append(f"statements:{stype}"),
    )
    monkeypatch.setattr("apps.market.services.prices.ingest_prices", ok("prices"))
    monkeypatch.setattr("apps.filings.services.document.get_latest_annual_context", ok("10-K"))
    monkeypatch.setattr("apps.filings.services.insider.ingest_insiders", ok("insiders"))
    monkeypatch.setattr("apps.market.services.dividends.ingest_dividends", ok("dividends"))
    return calls


@pytest.mark.django_db
def test_ensure_data_happy_path_runs_all_steps_in_order(ingest_calls, funnel_logs) -> None:
    errors = ensure_data("msft")
    assert errors == []
    assert ingest_calls == [
        "filings",
        "statements:income",
        "statements:balance",
        "statements:cash",
        "prices",
        "10-K",
        "insiders",
        "dividends",
    ]
    messages = [r.message for r in funnel_logs.records if r.message.startswith("MSFT")]
    assert "MSFT - Ingesta OK: filings" in messages
    assert "MSFT - Ingesta completa (8/8 pasos)" in messages
    assert all(r.levelname == "INFO" for r in funnel_logs.records)
    # Fase 37.3: telemetría de corrida persistida
    from apps.core.models import IngestionRun

    run = IngestionRun.objects.get(ticker="MSFT")
    assert run.ok_steps == 8
    assert run.corrupt_rejections == 0


@pytest.mark.django_db
def test_ensure_data_partial_failure_collects_error_and_continues(monkeypatch, funnel_logs) -> None:
    executed: list[str] = []

    def ok(label: str):
        def fn(*args, **kwargs):
            executed.append(label)

        return fn

    monkeypatch.setattr("apps.filings.services.ingestion.ingest_company", ok("filings"))

    def statements(ticker, stype, *, period="annual"):
        executed.append(f"statements:{stype}")

    monkeypatch.setattr("apps.fundamentals.services.statements.ingest_statements", statements)

    def boom_prices(ticker, **kwargs):
        raise RuntimeError("yfinance caído")

    monkeypatch.setattr("apps.market.services.prices.ingest_prices", boom_prices)
    monkeypatch.setattr("apps.filings.services.document.get_latest_annual_context", ok("10-K"))
    monkeypatch.setattr("apps.filings.services.insider.ingest_insiders", ok("insiders"))
    monkeypatch.setattr("apps.market.services.dividends.ingest_dividends", ok("dividends"))

    errors = ensure_data("ROTO")
    assert errors == ["prices: yfinance caído"]
    assert executed == [
        "filings",
        "statements:income",
        "statements:balance",
        "statements:cash",
        "10-K",
        "insiders",
        "dividends",
    ]
    messages = [r.message for r in funnel_logs.records if r.message.startswith("ROTO")]
    assert "ROTO - Ingesta fallida en prices: yfinance caído" in messages
    assert "ROTO - Ingesta incompleta (7/8 pasos OK)" in messages
    failed = [r for r in funnel_logs.records if "Ingesta fallida" in r.message]
    assert all(r.levelname == "ERROR" for r in failed)
    from apps.core.models import IngestionRun

    run = IngestionRun.objects.get(ticker="ROTO")
    assert run.ok_steps == 7  # filings+3 statements+10-K+insiders+dividends; prices falló
    assert "financials annual" not in run.errors or "prices" in run.errors


@pytest.mark.django_db
def test_ensure_data_total_failure_lists_all_labels(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("red caída")

    monkeypatch.setattr("apps.filings.services.ingestion.ingest_company", boom)
    monkeypatch.setattr("apps.fundamentals.services.statements.ingest_statements", boom)
    monkeypatch.setattr("apps.market.services.prices.ingest_prices", boom)
    monkeypatch.setattr("apps.filings.services.document.get_latest_annual_context", boom)
    monkeypatch.setattr("apps.filings.services.insider.ingest_insiders", boom)
    monkeypatch.setattr("apps.market.services.dividends.ingest_dividends", boom)

    errors = ensure_data("MUERTO")
    labels = [e.split(":")[0] for e in errors]
    assert labels == [
        "filings",
        "financials annual",
        "financials annual",
        "financials annual",
        "prices",
        "10-K context",
        "insiders",
        "dividends",
    ]


@pytest.mark.django_db
def test_ensure_data_counts_corrupt_rejections(monkeypatch) -> None:
    """Fase 37.3: CorruptStatementError se cuenta en la telemetría y NO bloquea ledger."""
    from apps.core.models import IngestionRun
    from apps.core.services.pipeline import ensure_data
    from apps.filings.models import IngestionBlock
    from apps.fundamentals.services.statements import CorruptStatementError

    def buda_income(ticker, stype, *, period="annual"):
        raise CorruptStatementError(f"{ticker} income: shares implausibles (14000)")

    monkeypatch.setattr("apps.filings.services.ingestion.ingest_company", lambda t: None)
    monkeypatch.setattr("apps.fundamentals.services.statements.ingest_statements", buda_income)
    monkeypatch.setattr("apps.market.services.prices.ingest_prices", lambda t, **k: None)
    monkeypatch.setattr("apps.filings.services.document.get_latest_annual_context", lambda t: None)
    monkeypatch.setattr("apps.filings.services.insider.ingest_insiders", lambda t: None)
    monkeypatch.setattr("apps.market.services.dividends.ingest_dividends", lambda t: None)

    errors = ensure_data("BUDA")
    assert sum("shares implausibles" in e for e in errors) == 3  # income+balance+cash
    run = IngestionRun.objects.get(ticker="BUDA")
    assert run.corrupt_rejections == 3
    assert not IngestionBlock.objects.filter(ticker="BUDA").exists()
