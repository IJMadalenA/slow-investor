"""Endpoints de solo lectura del portfolio.

Sin POST/PUT/DELETE por diseño: las compras/ventas se registran manualmente
desde NocoDB. Django solo expone la tabla al resto de la arquitectura.
"""

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Path, Router
from ninja.errors import HttpError

from apps.filings.models import Company
from apps.portfolio.schemas import PositionOut
from apps.portfolio.services import positions as positions_svc
from apps.portfolio.services import stress as stress_svc

router = Router(tags=["portfolio"])

TickerPath = Path(pattern=r"^[A-Za-z0-9.\-]{1,16}$")  # ty: ignore[call-non-callable]


@router.post("/portfolio/sync-teable", response=dict)
def sync_teable(request):
    """Sync Teable → Position (F54.quater): importa los trades registrados en
    la tabla Teable 'Positions'. Disparo manual/CLI o n8n."""
    from apps.portfolio.services.teable_sync import sync_positions_from_teable

    return sync_positions_from_teable()


@router.get("/portfolio/stress")
def portfolio_stress(request: HttpRequest) -> dict:
    """Vista agregada de estrés: P/L latente, pesos vs cap, Altman y ancla."""
    return stress_svc.portfolio_stress()


@router.get("/portfolio/positions", response=list[PositionOut])
def positions(request: HttpRequest) -> list[PositionOut]:
    return positions_svc.active_positions()


@router.get("/portfolio/positions/{ticker}", response=list[PositionOut])
def position_detail(request: HttpRequest, ticker: str = TickerPath) -> list[PositionOut]:
    company = get_object_or_404(Company, ticker=ticker.upper())
    result = positions_svc.active_positions(ticker)
    if not result:
        raise HttpError(404, f"sin posiciones activas para {company.ticker}")
    return result
