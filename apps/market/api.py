from datetime import date

from ninja import Path, Query, Router
from ninja.errors import HttpError
from pydantic import BaseModel, ConfigDict

from apps.fundamentals.models import Statement
from apps.market.models import DailyPrice
from apps.market.services import prices as prices_svc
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


def _latest_data(company_id: str, statement_type: str) -> dict | None:
    statement = (
        Statement.objects.filter(company_id=company_id, statement_type=statement_type)
        .order_by("-period_end")
        .first()
    )
    return statement.data if statement else None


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
    created, updated = prices_svc.ingest_prices(ticker, start_date=start, end_date=end)
    return {
        "ticker": ticker.upper(),
        "fetched": created + updated,
        "created": created,
        "updated": updated,
    }


@router.get("/companies/{ticker}/valuation", response=ValuationOut)
def valuation(request, ticker: str = TickerPath):
    price_row = prices_svc.latest_price(ticker)
    if price_row is None:
        raise HttpError(404, f"no hay precios para {ticker}: ejecuta POST /prices/ingest antes")
    company_id = price_row.company.id
    result = valuation_svc.compute_valuation(
        ticker,
        price_row.close,
        _latest_data(company_id, "income"),
        _latest_data(company_id, "balance"),
        _latest_data(company_id, "cash"),
    )
    return result
