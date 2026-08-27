from datetime import datetime

from ninja import Path, Query, Router, Schema
from ninja.errors import HttpError

from apps.filings.services.document import FilingNotFoundError
from apps.supply_chain.services import extract as svc
from apps.supply_chain.services import outcomes, verdict_store
from apps.supply_chain.services.llm import LLMError
from apps.supply_chain.services.tribunal import stale_buys

router = Router(tags=["supply-chain"])

TickerPath = Path(pattern=r"^[A-Za-z0-9.\-]{1,16}$")  # ty: ignore[call-non-callable]


class StaleBuyOut(Schema):
    ticker: str
    verdict: str
    age_days: int


class VerdictOut(Schema):
    ticker: str
    verdict: str
    rationale: str
    model: str
    source: str
    estimated_cost: float
    created_at: datetime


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


@router.get("/companies/{ticker}/verdicts", response=list[VerdictOut])
def verdict_history(
    request,
    ticker: str = TickerPath,
    limit: int = Query(default=20),  # ty: ignore[call-non-callable]
) -> list[VerdictOut]:
    rows = verdict_store.verdict_history(ticker, limit=min(max(limit, 1), 100))
    if not rows:
        raise HttpError(404, f"sin veredictos registrados para {ticker.upper()}")
    return [
        VerdictOut(
            ticker=ticker.upper(),
            verdict=row.verdict,
            rationale=row.rationale,
            model=row.model,
            source=row.source,
            estimated_cost=float(row.estimated_cost),
            created_at=row.created_at,
        )
        for row in rows
    ]


@router.get("/companies/{ticker}/verdicts/latest", response=VerdictOut)
def verdict_latest(request, ticker: str = TickerPath) -> VerdictOut:
    row = verdict_store.latest_verdict(ticker)
    if row is None:
        raise HttpError(404, f"sin veredictos registrados para {ticker.upper()}")
    return VerdictOut(
        ticker=row.company.ticker,
        verdict=row.verdict,
        rationale=row.rationale,
        model=row.model,
        source=row.source,
        estimated_cost=float(row.estimated_cost),
        created_at=row.created_at,
    )


@router.get("/tribunal/scorecard", response=dict)
def scorecard(request) -> dict:
    """Precisión histórica del Tribunal: hit-rate y alpha mediano vs universo."""
    return outcomes.build_scorecard()


@router.get("/tribunal/stale-buys", response=list[StaleBuyOut])
def tribunal_stale_buys(request, stale_days: int = 30):
    """Candidatos a re-chequeo (F55.2): BUY vigente sin re-deliberar en N días.

    Fuente única `tribunal.stale_buys` — la misma regla que alimenta las
    alertas diarias y el workflow 09. Orden por edad desc."""
    if stale_days < 1 or stale_days > 365:
        raise HttpError(422, "stale_days debe estar entre 1 y 365")
    return stale_buys(stale_days)


@router.post("/tribunal/score", response=dict)
def score(request):
    """Aprendizaje autónomo (F43): mide veredictos vencidos y alerta misses
    por Telegram. Disparo diario n8n (cron 10:00) o CLI score_verdicts."""
    return outcomes.run_daily_scoring()
