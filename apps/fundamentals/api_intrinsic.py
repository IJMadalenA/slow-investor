"""Endpoints del ancla intrínseca (Fase 59)."""

from __future__ import annotations

from django.shortcuts import get_object_or_404
from ninja import Path, Router, Schema
from ninja.errors import HttpError

from apps.filings.models import Company
from apps.fundamentals.services.intrinsic import watched_companies

router = Router(tags=["fundamentals"])

TickerPath = Path(pattern=r"^[A-Za-z0-9.\-]{1,16}$")  # ty: ignore[call-non-callable]


class IntrinsicOut(Schema):
    ticker: str
    period_end: str
    model_used: str
    fair_value: float
    dcf_value: float | None
    graham_value: float | None
    fcf: float | None
    net_debt: float | None
    eps_diluted: float | None
    shares_outstanding_diluted: float | None
    tangible_book_value: float | None
    warnings: list[str]


@router.get("/companies/{ticker}/intrinsic-value", response=IntrinsicOut)
def intrinsic_value(request, ticker: str = TickerPath):
    from apps.fundamentals.services.intrinsic import intrinsic_anchor

    company = get_object_or_404(Company, ticker=ticker.upper())
    fact = intrinsic_anchor(company)
    if fact is None or fact.fair_value is None:
        raise HttpError(
            404,
            f"sin ancla intrínseca para {company.ticker}: ejecuta fetch_intrinsic_anchors",
        )
    return IntrinsicOut(
        ticker=company.ticker,
        period_end=str(fact.period_end),
        model_used=fact.model_used,
        fair_value=float(fact.fair_value),
        dcf_value=float(fact.dcf_value) if fact.dcf_value is not None else None,
        graham_value=float(fact.graham_value) if fact.graham_value is not None else None,
        fcf=float(fact.fcf) if fact.fcf is not None else None,
        net_debt=float(fact.net_debt) if fact.net_debt is not None else None,
        eps_diluted=float(fact.eps_diluted) if fact.eps_diluted is not None else None,
        shares_outstanding_diluted=(
            float(fact.shares_outstanding_diluted)
            if fact.shares_outstanding_diluted is not None
            else None
        ),
        tangible_book_value=(
            float(fact.tangible_book_value) if fact.tangible_book_value is not None else None
        ),
        warnings=fact.warnings or [],
    )


@router.get("/tactics/watched-companies", response=list[str])
def watched(request) -> list[str]:
    """Tickers del universo vigilado (veredictos + descubrimiento + cartera)."""
    return list(watched_companies().values_list("ticker", flat=True)[:500])
