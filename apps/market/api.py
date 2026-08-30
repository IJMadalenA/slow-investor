from datetime import date

from django.shortcuts import get_object_or_404
from ninja import Path, Query, Router
from ninja.errors import HttpError
from pydantic import BaseModel, ConfigDict

from apps.core.services.client import PayloadInvalidError, UpstreamError
from apps.filings.models import Company
from apps.market.models import DailyPrice, DividendPayment
from apps.market.services import calendar as calendar_svc
from apps.market.services import dividends as dividends_svc
from apps.market.services import fair_value as fair_value_svc
from apps.market.services import prices as prices_svc
from apps.market.services import radar as radar_svc
from apps.market.services import valuation as valuation_svc

TickerPath = Path(pattern=r"^[A-Za-z0-9.\-]{1,16}$")  # ty: ignore[call-non-callable]

router = Router(tags=["market"])


class DailyPriceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    trade_date: date
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: float | None


class PricesIngestOut(BaseModel):
    ticker: str
    fetched: int
    created: int
    updated: int


class ValuationOut(BaseModel):
    ticker: str
    price: float | None
    shares_outstanding: float | None
    eps_ttm: float | None
    market_cap: float | None
    pe_ratio: float | None
    pb_ratio: float | None
    ps_ratio: float | None
    enterprise_value: float | None
    ebitda: float | None
    ev_to_ebitda: float | None
    dividend_yield: float | None
    net_income: float | None
    total_revenue: float | None
    total_equity: float | None


@router.get("/companies/{ticker}/prices", response=list[DailyPriceOut])
def list_prices(
    request,
    ticker: str = TickerPath,
    start: date | None = Query(None),  # ty: ignore[call-non-callable]
    end: date | None = Query(None),  # ty: ignore[call-non-callable]
):
    qs = DailyPrice.objects.filter(company__ticker=ticker.upper())
    if start:
        qs = qs.filter(trade_date__gte=start)
    if end:
        qs = qs.filter(trade_date__lte=end)
    if not qs.exists():
        raise HttpError(404, f"no hay precios para {ticker}: ejecuta POST /prices/ingest antes")
    return qs.order_by("-trade_date")[:400]


@router.post("/companies/{ticker}/prices/ingest", response=PricesIngestOut)
def ingest_prices(
    request,
    ticker: str = TickerPath,
    start: date | None = Query(None),  # ty: ignore[call-non-callable]
    end: date | None = Query(None),  # ty: ignore[call-non-callable]
):
    try:
        created, updated = prices_svc.ingest_prices(ticker, start_date=start, end_date=end)
    except (UpstreamError, PayloadInvalidError) as exc:
        raise HttpError(502, f"upstream de precios falló para {ticker.upper()}: {exc}") from None
    return {
        "ticker": ticker.upper(),
        "fetched": created + updated,
        "created": created,
        "updated": updated,
    }


@router.get("/companies/{ticker}/valuation", response=ValuationOut)
def valuation(request, ticker: str = TickerPath):
    company = get_object_or_404(Company, ticker=ticker.upper())
    result = valuation_svc.valuation_snapshot(company)
    if result is None:
        raise HttpError(404, f"no hay precios para {ticker}: ejecuta POST /prices/ingest antes")
    return result


class FairValueOut(BaseModel):
    ticker: str
    sector_key: str
    price: float | None
    fair_price: float | None
    upside_pct: float | None
    anchors: dict[str, float]
    vs_sector: dict[str, dict[str, float | None]]
    warnings: list[str]
    model: str | None = None
    as_of_period: str | None = None


@router.get("/companies/{ticker}/fair-value", response=FairValueOut)
def fair_value(request, ticker: str = TickerPath):
    """Ancla de la realidad (F41): precio justo por múltiplos sectoriales + upside."""
    get_object_or_404(Company, ticker=ticker.upper())
    return fair_value_svc.fair_value(ticker)


class DividendPaymentOut(BaseModel):
    ex_date: date
    amount: float


class DividendsOut(BaseModel):
    ticker: str
    has_dividend: bool
    streak_years: int
    label: str
    annual_totals: dict[str, float]
    last_vs_prev_pct: float | None
    payout_ratio: float | None
    payments: list[DividendPaymentOut]


@router.get("/companies/{ticker}/dividends", response=DividendsOut)
def dividends(request, ticker: str = TickerPath):
    """Columna vertebral de dividendos (F45): pagos + racha + payout."""
    company = get_object_or_404(Company, ticker=ticker.upper())
    profile = dividends_svc.dividend_profile(company)
    payments = DividendPayment.objects.filter(company=company).order_by("-ex_date")[:100]
    return {
        **profile,
        "payments": [{"ex_date": row.ex_date, "amount": row.amount} for row in payments],
    }


@router.get("/radar/compare")
def radar_compare(request, days: int = 7, limit: int = 12):
    """Comparador de candidatos (F52): últimos supervivientes con métricas rápidas."""
    if days < 1 or days > 365 or limit < 1 or limit > 50:
        raise HttpError(422, "days en 1-365 y limit en 1-50")
    return radar_svc.sweep_compare(days=days, limit=limit)


@router.get("/radar/sectors")
def radar_sectors(request, months: int = 6):
    """Rotación sectorial del radar (F52): joyas por sector y semana ISO."""
    if months < 1 or months > 24:
        raise HttpError(422, "months debe estar entre 1 y 24")
    return radar_svc.sector_rotation(months=months)


@router.get("/calendar/upcoming")
def calendar_upcoming(request, days_ahead: int = 45):
    """Calendario de eventos próximos (F52): ex-dividendos proyectados y
    ventanas esperadas del próximo filing sobre posiciones unido con watchlist.
    Todo estimado desde historial local — jamás presentado como dato cierto."""
    if days_ahead < 1 or days_ahead > 180:
        raise HttpError(422, "days_ahead debe estar entre 1 y 180")
    return calendar_svc.upcoming_events(days_ahead=days_ahead)
