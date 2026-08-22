"""Tests de la API de historial de veredictos (Fase 36 paso 4)."""

from __future__ import annotations

import pytest

from apps.filings.models import Company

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
