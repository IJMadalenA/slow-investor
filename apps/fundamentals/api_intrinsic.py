"""Endpoints del ancla intrínseca (Fase 59)."""

from __future__ import annotations

from django.shortcuts import get_object_or_404
from ninja import Path, Router, Schema
from ninja.errors import HttpError

from apps.filings.models import Company
from apps.fundamentals.models import ValuationFact
from apps.fundamentals.services.intrinsic import intrinsic_anchor, watched_companies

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
    company = get_object_or_404(Company, ticker=ticker.upper())
    fact = intrinsic_anchor(company)
    if fact is None or fact.fair_value is None:
        raise HttpError(
            404,
            f"sin ancla intrínseca para {company.ticker}: ejecuta fetch_intrinsic_anchors",
        )
    return _intrinsic_out(fact)


def _intrinsic_out(fact: ValuationFact) -> IntrinsicOut:
    return IntrinsicOut(
        ticker=fact.company.ticker,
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


@router.post("/companies/{ticker}/recalc-anchor", response=IntrinsicOut)
def recalc_anchor(request, ticker: str = TickerPath):
    """Recálculo FORZADO del ancla (dossier táctico): mismo cómputo, fila congelada."""
    from apps.fundamentals.services import intrinsic as intrinsic_svc

    company = get_object_or_404(Company, ticker=ticker.upper())
    try:
        fact = intrinsic_svc.recalc_anchor(company.ticker)
    except ValueError as exc:
        raise HttpError(404, str(exc)) from None
    if fact is None or fact.fair_value is None:
        raise HttpError(409, f"recálculo falló para {company.ticker}: sin estados suficientes")
    return _intrinsic_out(fact)


@router.get("/tactics/watched-companies", response=list[str])
def watched(request) -> list[str]:
    """Tickers del universo vigilado (veredictos + descubrimiento + cartera)."""
    return list(watched_companies().values_list("ticker", flat=True)[:500])
