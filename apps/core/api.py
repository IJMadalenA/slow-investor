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
