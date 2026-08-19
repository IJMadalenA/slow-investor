"""Tests del comando táctico `evaluate` (F29)."""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command

from apps.filings.models import Company
from apps.nlp.models import CompanySentiment, Polarity
from apps.supply_chain.services.tribunal import TribunalResult


@pytest.mark.django_db
def test_evaluate_command_full_report(monkeypatch) -> None:
    company = Company.objects.create(ticker="MSFT", name="Microsoft Corporation")
    CompanySentiment.objects.create(
        company=company, sentiment_score=-0.42, polarity=Polarity.BEARISH, headline_count=7
    )
    monkeypatch.setattr("apps.core.management.commands.evaluate.ensure_data", lambda ticker: [])
    monkeypatch.setattr(
        "apps.core.management.commands.evaluate.run_tribunal",
        lambda ticker, model=None: TribunalResult(
            ticker=ticker.upper(),
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="WEAK_SELL",
            rationale="dinosaurio rentable con deuda creciente",
        ),
    )
    monkeypatch.setattr(
        "apps.core.management.commands.evaluate._metrics_rows",
        lambda company: [("FCF (último FY)", "$4.5B"), ("Revenue CAGR 3Y", "2.1%")],
    )
    monkeypatch.setattr(
        "apps.core.management.commands.evaluate._flags_lines",
        lambda company, score: ["[SYSTEM FLAG: DECLINING VALUE TRAP]"],
    )

    out = StringIO()
    call_command("evaluate", ticker="msft", stdout=out)
    text = out.getvalue()

    assert "Microsoft Corporation" in text
    assert "MSFT" in text
    assert "$4.5B" in text
    assert "SENTIMIENTO (FinBERT): -0.42" in text
    assert "[bearish]" in text
    assert "DECLINING VALUE TRAP" in text
    assert "WEAK_SELL" in text
    assert "dinosaurio rentable con deuda creciente" in text


@pytest.mark.django_db
def test_evaluate_command_without_sentiment(monkeypatch) -> None:
    Company.objects.create(ticker="AAPL", name="Apple Inc.")
    monkeypatch.setattr("apps.core.management.commands.evaluate.ensure_data", lambda ticker: [])
    monkeypatch.setattr(
        "apps.core.management.commands.evaluate.run_tribunal",
        lambda ticker, model=None: TribunalResult(
            ticker=ticker.upper(),
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="BUY",
            rationale="búnker dominante",
        ),
    )
    monkeypatch.setattr("apps.core.management.commands.evaluate._metrics_rows", lambda company: [])
    monkeypatch.setattr(
        "apps.core.management.commands.evaluate._flags_lines", lambda company, score: []
    )

    out = StringIO()
    call_command("evaluate", ticker="aapl", stdout=out)
    text = out.getvalue()

    assert "Apple Inc." in text
    assert "sin datos de radar" in text
    assert "(sin banderas)" in text
    assert "BUY" in text
    assert "búnker dominante" in text


@pytest.mark.django_db
def test_evaluate_command_ingestion_failure(monkeypatch) -> None:
    from django.core.management.base import CommandError

    monkeypatch.setattr(
        "apps.core.management.commands.evaluate.ensure_data",
        lambda ticker: ["financials annual: UpstreamError"],
    )
    with pytest.raises(CommandError, match="ingesta incompleta"):
        call_command("evaluate", ticker="MSFT")
