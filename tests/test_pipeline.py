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
    monkeypatch.setattr(
        "apps.fundamentals.services.statements.normalize_statement_history",
        ok("ndeep history"),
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
        "ndeep history",
        "prices",
        "10-K",
        "insiders",
        "dividends",
    ]
    messages = [r.message for r in funnel_logs.records if r.message.startswith("MSFT")]
    assert "MSFT - Ingesta OK: filings" in messages
    assert "MSFT - Ingesta completa (9/9 pasos, 0 avisos soft)" in messages
    assert all(r.levelname == "INFO" for r in funnel_logs.records)
    # Fase 37.3: telemetría de corrida persistida
    from apps.core.models import IngestionRun

    run = IngestionRun.objects.get(ticker="MSFT")
    assert run.ok_steps == 9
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
    assert "ROTO - Ingesta incompleta (8/9 pasos OK)" in messages
    failed = [r for r in funnel_logs.records if "Ingesta fallida" in r.message]
    assert all(r.levelname == "ERROR" for r in failed)
    from apps.core.models import IngestionRun

    run = IngestionRun.objects.get(ticker="ROTO")
    assert run.ok_steps == 8  # filings+3 statements+ndeep+10-K+insiders+dividends; prices falló
    assert "financials annual" not in run.errors or "prices" in run.errors


@pytest.mark.django_db
def test_ensure_data_total_failure_lists_all_labels(monkeypatch) -> None:
    """Wrapper compatible: solo duros. Los 8 labels completos viven en detail."""

    def boom(*args, **kwargs):
        raise RuntimeError("red caída")

    monkeypatch.setattr("apps.filings.services.ingestion.ingest_company", boom)
    monkeypatch.setattr("apps.fundamentals.services.statements.ingest_statements", boom)
    monkeypatch.setattr("apps.market.services.prices.ingest_prices", boom)
    monkeypatch.setattr("apps.filings.services.document.get_latest_annual_context", boom)
    monkeypatch.setattr("apps.filings.services.insider.ingest_insiders", boom)
    monkeypatch.setattr("apps.market.services.dividends.ingest_dividends", boom)

    errors = ensure_data("MUERTO")
    hard_labels = [e.split(":")[0] for e in errors]
    assert hard_labels == [
        "filings",
        "financials annual",
        "financials annual",
        "financials annual",
        "prices",
    ]

    from apps.core.services.pipeline import ensure_data_detail

    all_errors, warnings = ensure_data_detail("MUERTO")
    assert [e.split(":")[0] for e in all_errors] == [
        "filings",
        "financials annual",
        "financials annual",
        "financials annual",
        "prices",
    ]
    assert [w.split(":")[0] for w in warnings] == ["10-K context", "insiders", "dividends"]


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


# --- F53: pasos soft (10-K/insiders/dividends) no bloquean la deliberación ---


@pytest.mark.django_db
def test_soft_step_failure_lands_in_warnings_not_errors(monkeypatch, funnel_logs) -> None:
    """Hallazgo RDDT: dividendo ausente (proveedor con payload roto) es
    negocio, no ingesta rota — aviso soft, cero error duro."""
    from apps.core.services.pipeline import ensure_data_detail

    def ok(label: str):
        def fn(*args, **kwargs):
            return None

        return fn

    monkeypatch.setattr("apps.filings.services.ingestion.ingest_company", ok("filings"))
    monkeypatch.setattr(
        "apps.fundamentals.services.statements.ingest_statements",
        lambda ticker, stype, *, period="annual": None,
    )
    monkeypatch.setattr("apps.market.services.prices.ingest_prices", ok("prices"))
    monkeypatch.setattr("apps.filings.services.document.get_latest_annual_context", ok("10-K"))
    monkeypatch.setattr("apps.filings.services.insider.ingest_insiders", ok("insiders"))

    def dead_provider(ticker, **kwargs):
        raise RuntimeError("fetch failed after 3 attempts")

    monkeypatch.setattr("apps.market.services.dividends.ingest_dividends", dead_provider)

    errors, warnings = ensure_data_detail("RDDT")

    assert errors == []  # los duros no se tocan
    assert len(warnings) == 1
    assert "dividends" in warnings[0]
    # Telemetría persiste igualmente (nada silencioso)
    from apps.core.models import IngestionRun

    run = IngestionRun.objects.get(ticker="RDDT")
    assert run.ok_steps == 8


@pytest.mark.django_db
def test_hard_step_failure_still_blocks(monkeypatch) -> None:
    """Precios caídos sigue siendo error duro aunque lo soft esté en avisos."""
    from apps.core.services.pipeline import ensure_data_detail

    monkeypatch.setattr("apps.filings.services.ingestion.ingest_company", lambda t: None)
    monkeypatch.setattr(
        "apps.fundamentals.services.statements.ingest_statements",
        lambda ticker, stype, *, period="annual": None,
    )

    def dead_prices(ticker, **kwargs):
        raise RuntimeError("upstream down")

    monkeypatch.setattr("apps.market.services.prices.ingest_prices", dead_prices)
    monkeypatch.setattr("apps.filings.services.document.get_latest_annual_context", lambda t: None)
    monkeypatch.setattr("apps.filings.services.insider.ingest_insiders", lambda t: None)

    def dead_dividends(ticker, **kwargs):
        raise RuntimeError("fetch failed after 3 attempts")

    monkeypatch.setattr("apps.market.services.dividends.ingest_dividends", dead_dividends)

    errors, warnings = ensure_data_detail("HARD")

    assert len(errors) == 1
    assert "prices" in errors[0]
    assert len(warnings) == 1
    assert "dividends" in warnings[0]
