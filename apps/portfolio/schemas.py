"""Schemas compartidos de portfolio (ninja + MCP)."""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel


class PositionOut(BaseModel):
    id: str
    ticker: str
    average_buy_price: Decimal
    shares: Decimal
    entry_date: date
    status: str
    created_at: date
