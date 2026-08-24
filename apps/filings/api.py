"""Endpoints REST de filings (Django-Ninja).

Cada endpoint = serialización + delegación al service. Sin lógica de negocio aquí.
"""

from datetime import date

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Path, Query, Router
from ninja.errors import HttpError
from pydantic import BaseModel, ConfigDict

from apps.core.services.client import PayloadInvalidError, UpstreamError
from apps.filings.models import Company, Filing, InsiderTransaction
from apps.filings.services import document as document_svc
from apps.filings.services.ingestion import ingest_company

router = Router(tags=["filings"])

TickerPath = Path(pattern=r"^[A-Za-z0-9.\-]{1,16}$")  # ty: ignore[call-non-callable]


class CompanyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ticker: str
    cik: str
    name: str
    sic: str
    exchange: str


class FilingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    accession_number: str
    form_type: str
    filing_date: date | None
    period_of_report: date | None
    primary_document: str
    source_url: str


class FilingFilters(BaseModel):
    form_type: str | None = None
    start: date | None = None
    end: date | None = None


class IngestOut(BaseModel):
    ticker: str
    fetched: int
    created: int
    existing: int
    invalid: int


class FilingContextOut(BaseModel):
    ticker: str
    accession_number: str
    form_type: str
    filing_date: date | None
    primary_document: str
    sections: dict[str, str]
    char_counts: dict[str, int]


@router.get("/companies/{ticker}", response=CompanyOut)
def company_detail(request: HttpRequest, ticker: str = TickerPath) -> Company:
    return get_object_or_404(Company, ticker=ticker.upper())


@router.get("/companies/{ticker}/filings", response=list[FilingOut])
def company_filings(
    request: HttpRequest,
    ticker: str = TickerPath,
    filters: FilingFilters = Query(...),  # ty: ignore[call-non-callable]
) -> list:
    company = get_object_or_404(Company, ticker=ticker.upper())
    qs = Filing.objects.filter(company=company)
    if filters.form_type:
        qs = qs.filter(form_type=filters.form_type.upper())
    if filters.start:
        qs = qs.filter(filing_date__gte=filters.start)
    if filters.end:
        qs = qs.filter(filing_date__lte=filters.end)
    return list(qs)


@router.post("/companies/{ticker}/ingest", response=IngestOut)
def company_ingest(request: HttpRequest, ticker: str = TickerPath) -> IngestOut:
    try:
        result = ingest_company(ticker)
    except (UpstreamError, PayloadInvalidError) as exc:
        raise HttpError(502, f"SEC upstream falló para {ticker.upper()}: {exc}") from None
    return IngestOut(
        ticker=result.company.ticker,
        fetched=result.stats.fetched,
        created=result.stats.created,
        existing=result.stats.existing,
        invalid=result.stats.invalid,
    )


@router.get("/companies/{ticker}/filings/latest-10k/context", response=FilingContextOut)
def latest_10k_context(request: HttpRequest, ticker: str = TickerPath) -> FilingContextOut:
    try:
        ctx = document_svc.get_latest_annual_context(ticker)
    except document_svc.FilingNotFoundError:
        raise HttpError(404, f"sin 10-K/20-F ingerido para {ticker.upper()}") from None
    return FilingContextOut(**document_svc.filing_context_to_dict(ctx))


class InsiderOut(BaseModel):
    transaction_date: date | None
    filing_date: date | None
    reporter_name: str
    reporter_role: str
    is_director: bool
    is_officer: bool
    is_ten_pct: bool
    shares: float | None
    price_per_share: float | None
    total_value: float | None


@router.get("/companies/{ticker}/insiders", response=list[InsiderOut])
def insiders(
    request,
    ticker: str = TickerPath,
    days: int = Query(default=90),  # ty: ignore[call-non-callable]
) -> list[InsiderOut]:
    """Compras open-market de insiders (código P) en los últimos N días (F44)."""
    company = get_object_or_404(Company, ticker=ticker.upper())
    from datetime import timedelta

    from django.utils import timezone

    since = timezone.now().date() - timedelta(days=max(days, 1))
    rows = InsiderTransaction.objects.filter(company=company, transaction_date__gte=since).order_by(
        "-transaction_date"
    )[:50]
    return [
        InsiderOut(
            transaction_date=row.transaction_date,
            filing_date=row.filing_date,
            reporter_name=row.reporter_name,
            reporter_role=row.reporter_role,
            is_director=row.is_director,
            is_officer=row.is_officer,
            is_ten_pct=row.is_ten_pct,
            shares=row.shares,
            price_per_share=row.price_per_share,
            total_value=row.total_value,
        )
        for row in rows
    ]
