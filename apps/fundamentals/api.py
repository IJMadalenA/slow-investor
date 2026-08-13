"""Endpoints REST de fundamentales (Django-Ninja).

GETs puros sin side effects; la ingestión es POST explícito (n8n lo orquesta).
"""

from datetime import date
from typing import Literal

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Path, Query, Router
from ninja.errors import HttpError
from pydantic import BaseModel, ConfigDict

from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.fundamentals.services.ratios import compute_ratios
from apps.fundamentals.services.statements import ingest_statements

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


@router.post("/companies/{ticker}/financials/ingest", response=IngestFinancialsOut)
def financials_ingest(
    request: HttpRequest,
    ticker: str = TickerPath,
    statement: StatementType = Query("all"),  # ty: ignore[call-non-callable]
) -> IngestFinancialsOut:
    symbol = ticker.upper()
    types = ("income", "balance", "cash") if statement == "all" else (statement,)
    created = 0
    existing = 0
    for statement_type in types:
        c, e = ingest_statements(symbol, statement_type)
        created += c
        existing += e
    return IngestFinancialsOut(
        ticker=symbol,
        statement_type=statement,
        created=created,
        existing=existing,
    )


@router.get("/companies/{ticker}/ratios", response=RatiosOut)
def ratios(request: HttpRequest, ticker: str = TickerPath) -> RatiosOut:
    company = get_object_or_404(Company, ticker=ticker.upper())
    statements = Statement.objects.filter(company=company)
    periods = set(statements.values_list("period_end", flat=True))
    common = sorted(
        p
        for p in periods
        if statements.filter(period_end=p, statement_type="income").exists()
        and statements.filter(period_end=p, statement_type="balance").exists()
        and statements.filter(period_end=p, statement_type="cash").exists()
    )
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
