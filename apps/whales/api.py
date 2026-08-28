"""API REST de ballenas (F56.d): consenso por ticker."""

from __future__ import annotations

from ninja import Path, Router

from apps.whales.services.consensus import get_whale_consensus

router = Router(tags=["whales"])

TickerPath = Path(pattern=r"^[A-Za-z0-9.\-]{1,16}$")  # ty: ignore[call-non-callable]


@router.get("/whales/consensus/{ticker}")
def whale_consensus(request, ticker: str = TickerPath, days: int = 90):
    """Consenso de compra de ballenas sobre un ticker (insiders + 13F +
    políticos). Nunca lanza: ticker sin datos → payload en cero."""
    if days < 1 or days > 365:
        from ninja.errors import HttpError

        raise HttpError(422, "days debe estar entre 1 y 365")
    return get_whale_consensus(ticker, days)
