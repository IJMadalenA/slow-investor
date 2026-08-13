"""Lectura de posiciones — solo lectura por diseño (filas inyectadas desde NocoDB)."""

from apps.portfolio.models import Position
from apps.portfolio.schemas import PositionOut


def to_out(position: Position) -> PositionOut:
    return PositionOut(
        id=str(position.id),
        ticker=position.company.ticker,
        average_buy_price=position.average_buy_price,
        shares=position.shares,
        entry_date=position.entry_date,
        status=position.status,
        created_at=position.created_at.date(),
    )


def active_positions(ticker: str | None = None) -> list[PositionOut]:
    qs = Position.objects.filter(status=Position.Status.ACTIVE).select_related("company")
    if ticker:
        qs = qs.filter(company__ticker=ticker.upper())
    return [to_out(p) for p in qs.order_by("-entry_date")]
