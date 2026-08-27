"""Panel de salud del sistema (Fase 37.3): telemetría de ingesta, solo lectura."""

from ninja import Router, Schema

from apps.core.services import ingestion_telemetry as svc

router = Router(tags=["health"])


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
