"""Panel de salud del sistema (Fase 37.3) y operaciones del universo (F53)."""

from ninja import Router, Schema

from apps.core.services import ingestion_telemetry as svc
from apps.filings.models import Company

router = Router(tags=["health"])


class UniverseOut(Schema):
    tickers: list[str]
    sources: dict[str, int]
    total: int


class EnsureDataOut(Schema):
    ticker: str
    ok: bool
    errors: list[str]


class ErrorAlertIn(Schema):
    workflow: str
    node: str
    error: str
    ticker: str = ""


class BlockReason(Schema):
    reason: str
    count: int


class WindowMetrics(Schema):
    runs: int
    successful_runs: int
    failed_runs: int
    corrupt_rejections: int
    statements_created: int


class HealthIngestionOut(Schema):
    blocks_total: int
    blocks_by_reason: list[BlockReason]
    last_24h: WindowMetrics
    last_7d: WindowMetrics


@router.get("/health/ingestion", response=HealthIngestionOut)
def ingestion_health(request) -> HealthIngestionOut:
    return HealthIngestionOut(**svc.build_report())


@router.get("/universe", response=UniverseOut)
def universe(request) -> UniverseOut:
    """Universo activo de ingesta (F53/F56.e.9): watchlist U posiciones U
    veredictos <180d U sweep <90d. Fuente de verdad del WF 01."""
    from apps.core.services.universe import active_universe

    return UniverseOut(**active_universe())


@router.post("/companies/{ticker}/ensure-data", response=EnsureDataOut)
def ensure_data(request, ticker: str) -> EnsureDataOut:
    """Ingesta idempotente completa de un ticker (F53): filings, statements,
    precios, 10-K, insiders y dividendos. Nunca lanza: errores → ok=False.
    Bloqueo estructural → ok=False sin tocar red. Telemetría incluida."""
    from apps.core.services.pipeline import ensure_data

    symbol = ticker.strip().upper()
    errors = ensure_data(symbol)
    return EnsureDataOut(ticker=symbol, ok=not errors, errors=errors)


@router.post("/alerts/error")
def error_alert(request, payload: ErrorAlertIn) -> dict:
    """Error de workflow n8n (F56.e.9/F57): persiste en SystemEvent (auditoría
    incluso sin Telegram) y envía por Telegram. L3 (aceptado): sin autenticación,
    como el resto de la API — superficie LAN-only, payload acotado."""
    from apps.core.models import SystemEvent
    from apps.core.services.alerts import send_telegram_alert

    company = (
        Company.objects.filter(ticker=payload.ticker.upper()).first() if payload.ticker else None
    )
    SystemEvent.objects.create(
        company=company,
        kind=SystemEvent.Kind.ERROR,
        message=f"{payload.workflow} · {payload.node}: {payload.error[:300]}",
        payload={"workflow": payload.workflow, "node": payload.node, "error": payload.error[:1000]},
    )
    text = f"🔴 ERROR · {payload.workflow}\nNodo: {payload.node}\nError: {payload.error[:300]}"
    if payload.ticker:
        text += f"\nTicker: {payload.ticker}"
    sent = send_telegram_alert(text)
    return {"sent": sent}


@router.get("/companies/{ticker}/brief", response=dict)
def company_brief(request, ticker: str, days: int = 90):
    """Briefing compuesto (F46): todo el contexto del Quant en una respuesta."""
    from django.shortcuts import get_object_or_404

    from apps.core.services.brief import company_brief as compose
    from apps.filings.models import Company

    get_object_or_404(Company, ticker=ticker.upper())
    return compose(ticker, days=days)


@router.post("/reports/weekly", response=dict)
def weekly_report(request):
    """Informe semanal (F47): digest de embudo, veredictos/drift, outcomes y
    joyas → Telegram. Disparo n8n lunes 10:00 o CLI/curl manual."""
    from apps.core.services.weekly_report import run_weekly_report

    return run_weekly_report()


@router.post("/margin/check", response=dict)
def margin_check(request):
    """Vigilante de margen (F49): cruza fair value vs precio en la watchlist
    y alerta Telegram los umbrales nuevos. Disparo tras el scoring diario."""
    from apps.core.services.margin_watch import run_margin_watch

    return run_margin_watch()


@router.post("/alerts/daily", response=dict)
def daily_alerts(request):
    """Alertas diarias (F54): ex-div de posiciones, ventanas de resultados y
    BUY caducados → Telegram. Disparo n8n diario 10:00 o CLI/curl manual."""
    from apps.core.services.daily_alerts import run_daily_alerts

    return run_daily_alerts()
