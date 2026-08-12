"""Tests de API de filings (integración: request real → DB test)."""

import pytest

from apps.filings.models import Company, Filing
from tests.test_filings_services import VALID_ITEM


@pytest.mark.django_db
def test_company_404(client) -> None:
    assert client.get("/api/v1/companies/NOPE").status_code == 404


@pytest.mark.django_db
def test_filings_list_and_filters(client) -> None:
    company = Company.objects.create(ticker="AAPL")
    Filing.objects.create(
        company=company,
        accession_number="a1",
        form_type="10-K",
        filing_date="2024-11-01",
    )
    Filing.objects.create(
        company=company,
        accession_number="a2",
        form_type="10-Q",
        filing_date="2025-02-01",
    )

    resp = client.get("/api/v1/companies/AAPL/filings")
    assert resp.status_code == 200
    assert len(resp.json()) == 2

    resp = client.get("/api/v1/companies/AAPL/filings", {"form_type": "10-K"})
    assert len(resp.json()) == 1
    assert resp.json()[0]["form_type"] == "10-K"

    resp = client.get("/api/v1/companies/AAPL/filings", {"start": "2025-01-01"})
    assert len(resp.json()) == 1
    assert resp.json()[0]["accession_number"] == "a2"

    resp = client.get("/api/v1/companies/AAPL/filings", {"end": "2024-12-31"})
    assert len(resp.json()) == 1
    assert resp.json()[0]["accession_number"] == "a1"


@pytest.mark.django_db
def test_ingest_endpoint(monkeypatch: pytest.MonkeyPatch, client) -> None:
    import apps.filings.services.ingestion as svc

    monkeypatch.setattr(
        svc,
        "get_company_filings",
        lambda ticker, *, fetcher=None: [VALID_ITEM],
    )
    resp = client.post("/api/v1/companies/aapl/ingest")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ticker"] == "AAPL"
    assert body["created"] == 1
    assert body["existing"] == 0

    resp = client.post("/api/v1/companies/aapl/ingest")
    body = resp.json()
    assert body["created"] == 0
    assert body["existing"] == 1
    assert Filing.objects.count() == 1
