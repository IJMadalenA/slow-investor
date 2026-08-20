"""Tests del extractor EDGAR 10-K (F31.1): servicio y comando fetch_10k."""

from __future__ import annotations

from datetime import date
from io import StringIO

import pytest
from django.core.management import call_command

from apps.filings.models import Company, Filing10K
from apps.filings.services.document import FilingContext


def _fake_context() -> FilingContext:
    return FilingContext(
        ticker="LMT",
        accession_number="0000936468-25-000123",
        form_type="10-K",
        filing_date=date(2025, 2, 10),
        primary_document="lmt-10k.htm",
        sections={
            "business": "We sell defense systems." * 20,
            "risk_factors": "Risks from Chinese rare earths." * 20,
            "legal_proceedings": "Pending patent litigation." * 20,
            "mda": "Backlog grew this year." * 20,
        },
        char_counts={"business": 100, "risk_factors": 100, "legal_proceedings": 100, "mda": 100},
    )


@pytest.mark.django_db
def test_extract_10k_persists_four_items(monkeypatch) -> None:
    Company.objects.create(ticker="LMT")
    monkeypatch.setattr(
        "apps.filings.services.edgar_parser.get_latest_annual_context",
        lambda ticker, fetcher=None: _fake_context(),
    )
    from apps.filings.services.edgar_parser import extract_10k

    record = extract_10k("lmt")
    assert "We sell defense systems." in record.item_1_text
    assert "Chinese rare earths" in record.item_1a_text
    assert "patent litigation" in record.item_3_legal
    assert "Backlog grew" in record.item_7_mda
    assert record.accession_number == "0000936468-25-000123"
    assert record.filing_date == date(2025, 2, 10)


@pytest.mark.django_db
def test_extract_10k_upsert_idempotent(monkeypatch) -> None:
    Company.objects.create(ticker="LMT")
    monkeypatch.setattr(
        "apps.filings.services.edgar_parser.get_latest_annual_context",
        lambda ticker, fetcher=None: _fake_context(),
    )
    from apps.filings.services.edgar_parser import extract_10k

    extract_10k("LMT")
    extract_10k("LMT")
    assert Filing10K.objects.count() == 1


@pytest.mark.django_db
def test_fetch_10k_command_prints_counts_and_preview(monkeypatch) -> None:
    company = Company.objects.create(ticker="LMT")
    monkeypatch.setattr("apps.filings.management.commands.fetch_10k.ensure_data", lambda t: [])
    monkeypatch.setattr(
        "apps.filings.management.commands.fetch_10k.extract_10k",
        lambda t: Filing10K.objects.create(
            company=company,
            accession_number="acc",
            filing_date=date(2025, 2, 10),
            item_1_text="We sell defense systems. " * 10,
            item_1a_text="Risks from Chinese rare earths. " * 5,
            item_3_legal="Pending patent litigation.",
            item_7_mda="Backlog grew this year.",
        ),
    )
    out = StringIO()
    call_command("fetch_10k", ticker="lmt", stdout=out)
    text = out.getvalue()

    assert "ITEM 1 (Business)" in text
    assert "ITEM 1A (Risk Factors)" in text
    assert "ITEM 3 (Legal)" in text
    assert "ITEM 7 (MD&A)" in text
    assert "We sell defense systems." in text  # preview visible
    assert "Backlog grew this year." in text
    # Conteo de palabras presente (Business = 40 palabras).
    assert "40" in text
