"""Endpoints de solo lectura del portfolio.

Sin POST/PUT/DELETE por diseño: las compras/ventas se registran manualmente
desde NocoDB. Django solo expone la tabla al resto de la arquitectura.
"""

from datetime import date
from decimal import Decimal

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Path, Router
from ninja.errors import HttpError
from pydantic import BaseModel

from apps.filings.models import Company
from apps.portfolio.models import Position

router = Router(tags=["portfolio"])

TickerPath = Path(pattern=r"^[A-Za-z0-9.\-]{1,16}$")  # ty: ignore[call-non-callable]


class PositionOut(BaseModel):
    id: str
    ticker: str
    average_buy_price: Decimal
    shares: Decimal
    entry_date: date
    status: str
    created_at: date


def _to_out(position: Position) -> PositionOut:
    return PositionOut(
        id=str(position.id),
        ticker=position.company.ticker,
        average_buy_price=position.average_buy_price,
        shares=position.shares,
        entry_date=position.entry_date,
        status=position.status,
        created_at=position.created_at.date(),
    )


@router.get("/portfolio/positions", response=list[PositionOut])
def positions(request: HttpRequest) -> list[PositionOut]:
    qs = (
        Position.objects.filter(status=Position.Status.ACTIVE)
        .select_related("company")
        .order_by("-entry_date")
    )
    return [_to_out(p) for p in qs]


@router.get("/portfolio/positions/{ticker}", response=list[PositionOut])
def position_detail(request: HttpRequest, ticker: str = TickerPath) -> list[PositionOut]:
    company = get_object_or_404(Company, ticker=ticker.upper())
    qs = (
        Position.objects.filter(company=company, status=Position.Status.ACTIVE)
        .select_related("company")
        .order_by("-entry_date")
    )
    if not qs.exists():
        raise HttpError(404, f"sin posiciones activas para {ticker.upper()}")
    return [_to_out(p) for p in qs]
