"""Tests de la API de historial de veredictos (Fase 36 paso 4)."""

from __future__ import annotations

import pytest

from apps.filings.models import Company
from apps.supply_chain.models import TribunalVerdict

from .test_verdict_store import _result, record_verdict


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="MSFT", name="Microsoft Corporation")


@pytest.mark.django_db
def test_api_verdict_history_and_latest(company: Company) -> None:
    from django.test import Client

    record_verdict(_result(verdict="BUY"), source="hunt")
    record_verdict(_result(verdict="SELL"), source="monitor")

    client = Client()
    response = client.get("/api/v1/companies/MSFT/verdicts")
    assert response.status_code == 200
    body = response.json()
    assert [row["verdict"] for row in body] == ["SELL", "BUY"]
    assert body[0]["source"] == "monitor"
    assert body[0]["ticker"] == "MSFT"

    latest = client.get("/api/v1/companies/MSFT/verdicts/latest")
    assert latest.status_code == 200
    assert latest.json()["verdict"] == "SELL"

    missing = client.get("/api/v1/companies/NOPE/verdicts/latest")
    assert missing.status_code == 404


@pytest.mark.django_db
def test_api_tribunal_scorecard_empty_and_populated(company: Company) -> None:
    from datetime import timedelta

    from django.test import Client
    from django.utils import timezone as dj_timezone

    from apps.market.models import DailyPrice
    from apps.supply_chain.models import VerdictOutcome
    from apps.supply_chain.services.outcomes import ensure_outcomes

    client = Client()
    empty = client.get("/api/v1/tribunal/scorecard")
    assert empty.status_code == 200
    assert empty.json()["n"] == 0

    verdict = record_verdict(_result(verdict="BUY"), source="hunt")
    assert verdict is not None
    TribunalVerdict.objects.filter(pk=verdict.pk).update(
        created_at=dj_timezone.now() - timedelta(days=200)
    )
    start = (dj_timezone.now() - timedelta(days=200)).date()
    DailyPrice.objects.create(company=company, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=company, trade_date=start + timedelta(days=183), close=115.0)
    flat = Company.objects.create(ticker="FLAT")
    DailyPrice.objects.create(company=flat, trade_date=start, close=50.0)
    DailyPrice.objects.create(company=flat, trade_date=start + timedelta(days=183), close=50.0)
    ensure_outcomes(horizon_months=6)
    assert VerdictOutcome.objects.get().status == "MATURED"

    body = client.get("/api/v1/tribunal/scorecard").json()
    assert body["n"] == 1
    assert body["by_source"]["hunt"]["hits"] == 1


@pytest.mark.django_db
def test_api_score_endpoint_measures_and_alerts(company: Company, monkeypatch) -> None:
    """F43: POST /tribunal/score mide vencidos y dispara la alerta batch."""
    from datetime import timedelta

    from django.test import Client
    from django.utils import timezone as dj_timezone

    from apps.market.models import DailyPrice
    from apps.supply_chain.services.outcomes import ensure_outcomes

    sent: list[str] = []

    import apps.core.services.alerts as alerts_mod

    monkeypatch.setattr(alerts_mod, "send_telegram_alert", lambda text: sent.append(text) or True)

    verdict = record_verdict(_result(verdict="BUY"), source="hunt")
    assert verdict is not None
    TribunalVerdict.objects.filter(pk=verdict.pk).update(
        created_at=dj_timezone.now() - timedelta(days=200)
    )
    start = (dj_timezone.now() - timedelta(days=200)).date()
    end = (dj_timezone.now() - timedelta(days=17)).date()
    DailyPrice.objects.create(company=company, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=company, trade_date=end, close=90.0)
    flat = Company.objects.create(ticker="MKT4")
    DailyPrice.objects.create(company=flat, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=flat, trade_date=end, close=100.0)

    client = Client()
    response = client.post("/api/v1/tribunal/score")
    assert response.status_code == 200
    body = response.json()
    assert body["stats"]["measured"] == 1
    assert body["alerted"] is True
    assert len(sent) == 1
    assert "❌ MSFT BUY" in sent[0]

    # Idempotente: segunda llamada no re-alerta ni re-mide.
    again = client.post("/api/v1/tribunal/score").json()
    assert again["stats"]["measured"] == 0
    assert again["alerted"] is False
    assert len(sent) == 1
    # La corrida de arriba ya midió; limpiar para no contaminar otros tests.
    ensure_outcomes(horizon_months=6)
