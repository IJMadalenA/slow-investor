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


@pytest.mark.django_db
def test_latest_10k_context_endpoint(monkeypatch: pytest.MonkeyPatch, client) -> None:
    import apps.filings.services.document as doc_svc

    company = Company.objects.create(ticker="AAPL")
    Filing.objects.create(
        company=company,
        accession_number="0000320193-25-000079",
        form_type="10-K",
        filing_date="2025-10-31",
        primary_document="aapl-20250927.htm",
        source_url="https://www.sec.gov/Archives/edgar/data/320193/0000320193-25-000079-index.htm",
    )
    monkeypatch.setattr(
        doc_svc,
        "fetch_document_text",
        lambda filing, fetcher=None: (
            "Item 1. Business\nWe sell widgets.\nItem 1A. Risk Factors\nRisks.\n"
        ),
    )
    resp = client.get("/api/v1/companies/AAPL/filings/latest-10k/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["form_type"] == "10-K"
    assert "We sell widgets." in body["sections"]["business"]
    assert body["char_counts"]["business"] > 0
    assert body["char_counts"]["risk_factors"] > 0


@pytest.mark.django_db
def test_latest_10k_context_404_no_company(client) -> None:
    assert client.get("/api/v1/companies/NOPE/filings/latest-10k/context").status_code == 404


@pytest.mark.django_db
def test_latest_10k_context_404_no_annual_forms(client) -> None:
    Company.objects.create(ticker="AAPL")
    assert client.get("/api/v1/companies/AAPL/filings/latest-10k/context").status_code == 404


@pytest.mark.django_db
def test_invalid_ticker_returns_422_not_500(client) -> None:
    ticker = "TOO-LONG-TICKER-XXX"
    assert client.get(f"/api/v1/companies/{ticker}/filings").status_code == 422
    assert client.post(f"/api/v1/companies/{ticker}/ingest").status_code == 422


@pytest.mark.django_db
def test_ingest_endpoint_upstream_error_502(monkeypatch: pytest.MonkeyPatch, client) -> None:
    from apps.core.services.client import UpstreamError
    from apps.filings import api as filings_api

    def boom(ticker: str) -> None:
        raise UpstreamError("SEC timeout")

    monkeypatch.setattr(filings_api, "ingest_company", boom)
    resp = client.post("/api/v1/companies/aapl/ingest")
    assert resp.status_code == 502
    assert "SEC upstream" in resp.json()["detail"]
