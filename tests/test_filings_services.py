"""Tests de servicios de filings: parseo puro + upsert idempotente + ingest E2E."""

from datetime import date

import pytest

from apps.filings.models import Company, Filing
from apps.filings.services.ingestion import (
    ingest_company,
    parse_filing_item,
    upsert_filing,
)

VALID_ITEM = {
    "accession_number": "0000320193-24-000005",
    "report_type": "10-K",
    "filing_date": "2024-11-01",
    "report_date": "2024-09-28",
    "primary_doc": "aapl-20240928.htm",
    "filing_detail_url": "https://www.sec.gov/Archives/edgar/data/320193/1",
}

OTHER_ITEM = {
    "accession_number": "0000320193-25-000006",
    "report_type": "10-Q",
    "filing_date": "2025-02-01",
    "report_date": "2024-12-28",
    "primary_doc": "aapl-20241228.htm",
    "filing_detail_url": "https://www.sec.gov/Archives/edgar/data/320193/2",
}


def test_parse_filing_item_maps_fields() -> None:
    fields = parse_filing_item(VALID_ITEM)
    assert fields is not None
    assert fields.accession_number == "0000320193-24-000005"
    assert fields.form_type == "10-K"
    assert fields.filing_date == date(2024, 11, 1)
    assert fields.period_of_report == date(2024, 9, 28)
    assert fields.primary_document == "aapl-20240928.htm"


def test_parse_filing_item_rejects_missing_essentials() -> None:
    assert parse_filing_item({}) is None
    assert parse_filing_item({"accession_number": "x"}) is None
    assert parse_filing_item({"report_type": "10-K"}) is None


def test_parse_filing_item_bad_date_becomes_none() -> None:
    item = {**VALID_ITEM, "filing_date": "not-a-date"}
    fields = parse_filing_item(item)
    assert fields is not None
    assert fields.filing_date is None


@pytest.mark.django_db
def test_upsert_filing_idempotent() -> None:
    company = Company.objects.create(ticker="AAPL")
    fields = parse_filing_item(VALID_ITEM)
    assert fields is not None
    assert upsert_filing(company, fields) == "created"
    assert upsert_filing(company, fields) == "existing"
    assert Filing.objects.count() == 1


@pytest.mark.django_db
def test_ingest_company_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    import apps.filings.services.ingestion as svc

    monkeypatch.setattr(
        svc,
        "get_company_filings",
        lambda ticker, *, fetcher=None: [VALID_ITEM, OTHER_ITEM, {}],
    )
    result = ingest_company("aapl")
    assert result.company.ticker == "AAPL"
    assert result.stats.fetched == 3
    assert result.stats.created == 2
    assert result.stats.invalid == 1
    assert Company.objects.count() == 1
    assert Filing.objects.count() == 2

    again = ingest_company("aapl")
    assert again.stats.created == 0
    assert again.stats.existing == 2
    assert Filing.objects.count() == 2
