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

from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.fundamentals.services.ratios import compute_ratios
from apps.fundamentals.services.scoring import (
    altman_zone,
    calculate_altman_z_score,
    calculate_piotroski_f_score,
)
from apps.fundamentals.services.statements import ingest_statements
from apps.market.models import DailyPrice
from apps.market.services.valuation import market_cap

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


def _common_periods(statements: Any) -> list[Any]:
    periods = set(statements.values_list("period_end", flat=True))
    return sorted(
        p
        for p in periods
        if statements.filter(period_end=p, statement_type="income").exists()
        and statements.filter(period_end=p, statement_type="balance").exists()
        and statements.filter(period_end=p, statement_type="cash").exists()
    )


@router.get("/companies/{ticker}/ratios", response=RatiosOut)
def ratios(request: HttpRequest, ticker: str = TickerPath) -> RatiosOut:
    company = get_object_or_404(Company, ticker=ticker.upper())
    statements = Statement.objects.filter(company=company)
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
    statements = Statement.objects.filter(company=company)
    common = _common_periods(statements)
    if not common:
        raise HttpError(404, "faltan statements: ejecuta POST /financials/ingest antes")
    period_end = common[-1]
    previous_period_end = common[-2] if len(common) > 1 else None

    def merged(period: date) -> dict[str, Any]:
        income = statements.get(period_end=period, statement_type="income").data
        balance = statements.get(period_end=period, statement_type="balance").data
        cash = statements.get(period_end=period, statement_type="cash").data
        return {**balance, **income, **cash}

    current = merged(period_end)
    previous = merged(previous_period_end) if previous_period_end is not None else {}

    latest_price = DailyPrice.objects.filter(company=company).order_by("-trade_date").first()
    shares = current.get("weighted_ave_diluted_shares_os") or current.get(
        "weighted_ave_basic_shares_os"
    )
    mcap = market_cap(
        latest_price.close if latest_price is not None else None,
        float(shares) if shares is not None else None,
    )

    piotroski = calculate_piotroski_f_score(current, previous)
    z_score = calculate_altman_z_score(current, mcap)
    return ScoringOut(
        ticker=company.ticker,
        period_end=period_end,
        previous_period_end=previous_period_end,
        piotroski_score=piotroski,
        altman_z_score=z_score,
        altman_zone=altman_zone(z_score),
        market_cap=mcap,
    )
