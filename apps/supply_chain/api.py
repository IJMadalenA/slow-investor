from ninja import Path, Query, Router
from ninja.errors import HttpError

from apps.filings.services.document import FilingNotFoundError
from apps.supply_chain.services import extract as svc
from apps.supply_chain.services.llm import LLMError

router = Router(tags=["supply-chain"])

TickerPath = Path(pattern=r"^[A-Za-z0-9.\-]{1,16}$")  # ty: ignore[call-non-callable]


@router.post("/companies/{ticker}/supply-chain/analyze", response=svc.SupplyChainResult)
def analyze(
    request,
    ticker: str = TickerPath,
    refresh: bool = False,
    model: str | None = Query(default=None),  # ty: ignore[call-non-callable]
) -> svc.SupplyChainResult:
    try:
        return svc.analyze_company(ticker, refresh=refresh, model=model)
    except FilingNotFoundError as exc:
        raise HttpError(404, str(exc)) from exc
    except LLMError as exc:
        raise HttpError(503, f"análisis LLM falló: {exc}") from exc


@router.get("/companies/{ticker}/supply-chain", response=svc.SupplyChainResult)
def latest(request, ticker: str = TickerPath) -> svc.SupplyChainResult:
    try:
        return svc.latest_result(ticker)
    except FilingNotFoundError as exc:
        raise HttpError(404, str(exc)) from exc
