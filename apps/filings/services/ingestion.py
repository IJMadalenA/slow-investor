"""Ingestión idempotente de filings SEC.

Flujo: fetcher openbb → parse (puro) → upsert por unique constraint.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from apps.core.services.sec import get_company_filings
from apps.filings.models import Company, Filing


@dataclass(frozen=True)
class FilingFields:
    accession_number: str
    form_type: str
    filing_date: date | None
    period_of_report: date | None
    primary_document: str
    source_url: str


@dataclass
class IngestStats:
    fetched: int = 0
    created: int = 0
    existing: int = 0
    invalid: int = 0


@dataclass(frozen=True)
class IngestResult:
    company: Company
    stats: IngestStats


def _to_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def parse_filing_item(item: dict[str, Any]) -> FilingFields | None:
    """Mapea un item openbb-sec → FilingFields. None si falta lo esencial."""
    accession = str(item.get("accession_number") or "").strip()
    form_type = str(item.get("report_type") or "").strip()
    if not accession or not form_type:
        return None
    return FilingFields(
        accession_number=accession,
        form_type=form_type,
        filing_date=_to_date(item.get("filing_date")),
        period_of_report=_to_date(item.get("report_date")),
        primary_document=str(item.get("primary_doc") or ""),
        source_url=str(item.get("filing_detail_url") or ""),
    )


def upsert_filing(company: Company, fields: FilingFields) -> str:
    """Crea o detecta existente por unique constraint. Devuelve 'created' | 'existing'."""
    _, created = Filing.objects.get_or_create(
        company=company,
        accession_number=fields.accession_number,
        form_type=fields.form_type,
        defaults={
            "filing_date": fields.filing_date,
            "period_of_report": fields.period_of_report,
            "primary_document": fields.primary_document,
            "source_url": fields.source_url,
        },
    )
    return "created" if created else "existing"


def ingest_company(ticker: str, *, fetcher: Any = None) -> IngestResult:
    symbol = ticker.upper().strip()
    company, _ = Company.objects.get_or_create(ticker=symbol)
    from apps.filings.services.profile import enrich_company

    enrich_company(company)
    items = get_company_filings(symbol, fetcher=fetcher)
    stats = IngestStats(fetched=len(items))
    for item in items:
        fields = parse_filing_item(item)
        if fields is None:
            stats.invalid += 1
            continue
        if upsert_filing(company, fields) == "created":
            stats.created += 1
        else:
            stats.existing += 1
    return IngestResult(company=company, stats=stats)
