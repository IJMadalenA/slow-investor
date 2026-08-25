"""Endpoints REST de fundamentales (Django-Ninja).

GETs puros sin side effects; la ingestión es POST explícito (n8n lo orquesta).
"""

from datetime import date
from typing import Any, Literal

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Path, Query, Router
from ninja.errors import HttpError
from pydantic import BaseModel, ConfigDict

from apps.core.services.client import PayloadInvalidError, UpstreamError
from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.fundamentals.services.ratios import compute_ratios
from apps.fundamentals.services.scoring import (
    altman_zone,
    calculate_altman_z_score,
    calculate_piotroski_f_score,
    scoring_snapshot,
)
from apps.fundamentals.services.statements import common_periods, ingest_statements
from apps.fundamentals.services.trends import quality_trends

router = Router(tags=["fundamentals"])

TickerPath = Path(pattern=r"^[A-Za-z0-9.\-]{1,16}$")  # ty: ignore[call-non-callable]


class StatementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    statement_type: str
    period_end: date
    fiscal_year: int | None
    fiscal_period: str
    currency: str
    data: dict


class FinancialsFilters(BaseModel):
    statement: str | None = None
    period: str | None = None


class IngestFinancialsOut(BaseModel):
    ticker: str
    statement_type: str
    created: int
    existing: int


class RatiosOut(BaseModel):
    ticker: str
    period_end: date
    ratios: dict[str, float | None]


class ScoringOut(BaseModel):
    ticker: str
    period_end: date
    previous_period_end: date | None
    piotroski_score: int | None
    altman_z_score: float | None
    altman_zone: str | None
    market_cap: float | None


@router.get("/companies/{ticker}/financials", response=list[StatementOut])
def financials(
    request: HttpRequest,
    ticker: str = TickerPath,
    filters: FinancialsFilters = Query(...),  # ty: ignore[call-non-callable]
) -> list:
    company = get_object_or_404(Company, ticker=ticker.upper())
    qs = Statement.objects.filter(company=company)
    if filters.statement:
        qs = qs.filter(statement_type=filters.statement.lower())
    if filters.period:
        qs = qs.filter(period_end=filters.period)
    return list(qs)


StatementType = Literal["all", "income", "balance", "cash"]
PeriodType = Literal["annual", "quarter"]


@router.post("/companies/{ticker}/financials/ingest", response=IngestFinancialsOut)
def financials_ingest(
    request: HttpRequest,
    ticker: str = TickerPath,
    statement: StatementType = Query("all"),  # ty: ignore[call-non-callable]
    period: PeriodType = Query("annual"),  # ty: ignore[call-non-callable]
) -> IngestFinancialsOut:
    symbol = ticker.upper()
    types = ("income", "balance", "cash") if statement == "all" else (statement,)
    created = 0
    existing = 0
    try:
        for statement_type in types:
            c, e = ingest_statements(symbol, statement_type, period=period)
            created += c
            existing += e
    except (UpstreamError, PayloadInvalidError) as exc:
        raise HttpError(502, f"SEC upstream falló para {symbol}: {exc}") from None
    return IngestFinancialsOut(
        ticker=symbol,
        statement_type=statement,
        created=created,
        existing=existing,
    )


def _common_periods(statements: Any) -> list[Any]:
    return common_periods(statements)


@router.get("/companies/{ticker}/ratios", response=RatiosOut)
def ratios(request: HttpRequest, ticker: str = TickerPath) -> RatiosOut:
    company = get_object_or_404(Company, ticker=ticker.upper())
    statements = Statement.objects.filter(company=company, fiscal_period="FY")
    common = _common_periods(statements)
    if not common:
        raise HttpError(404, "faltan statements: ejecuta POST /financials/ingest antes")
    period_end = common[-1]
    income = statements.get(period_end=period_end, statement_type="income")
    balance = statements.get(period_end=period_end, statement_type="balance")
    cash = statements.get(period_end=period_end, statement_type="cash")
    return RatiosOut(
        ticker=company.ticker,
        period_end=period_end,
        ratios=compute_ratios(income.data, balance.data, cash.data),
    )


@router.get("/companies/{ticker}/scoring", response=ScoringOut)
def scoring(request: HttpRequest, ticker: str = TickerPath) -> ScoringOut:
    company = get_object_or_404(Company, ticker=ticker.upper())
    snapshot = scoring_snapshot(company)
    if snapshot is None:
        raise HttpError(404, "faltan statements: ejecuta POST /financials/ingest antes")
    piotroski = calculate_piotroski_f_score(snapshot.current, snapshot.previous)
    z_score = calculate_altman_z_score(snapshot.current, snapshot.market_cap)
    return ScoringOut(
        ticker=company.ticker,
        period_end=snapshot.period_end,
        previous_period_end=snapshot.previous_period_end,
        piotroski_score=piotroski,
        altman_z_score=z_score,
        altman_zone=altman_zone(z_score),
        market_cap=snapshot.market_cap,
    )


@router.get("/companies/{ticker}/trends")
def trends(
    request: HttpRequest,
    ticker: str = TickerPath,
    years: int = 5,
) -> list:
    """Serie anual de Piotroski F y Altman Z con market cap reconstruido."""
    company = get_object_or_404(Company, ticker=ticker.upper())
    if years < 1 or years > 20:
        raise HttpError(422, "years debe estar entre 1 y 20")
    try:
        return quality_trends(company.ticker, years=years)
    except ValueError as exc:
        raise HttpError(404, str(exc)) from None
