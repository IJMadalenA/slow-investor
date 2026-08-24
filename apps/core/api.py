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
