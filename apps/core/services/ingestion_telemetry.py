"""Panel de salud de ingesta (Fase 37.3): agregaciones ORM, cero APM externo.

Toda la lógica vive aquí; el endpoint (apps/core/api.py) solo delega.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from django.db.models import Count, F, Q, Sum
from django.utils import timezone

WINDOW_DAYS = {"last_24h": 1, "last_7d": 7}


def _window_metrics(since: datetime) -> dict[str, int]:
    from apps.core.models import IngestionRun
    from apps.fundamentals.models import Statement

    agg = IngestionRun.objects.filter(created_at__gte=since).aggregate(
        runs=Count("id"),
        successful=Count("id", filter=Q(ok_steps=F("total_steps"))),
        corrupt=Sum("corrupt_rejections"),
    )
    runs = agg["runs"] or 0
    successful = agg["successful"] or 0
    return {
        "runs": runs,
        "successful_runs": successful,
        "failed_runs": runs - successful,
        "corrupt_rejections": agg["corrupt"] or 0,
        "statements_created": Statement.objects.filter(created_at__gte=since).count(),
    }


def build_report() -> dict[str, Any]:
    """Payload completo del panel: ledger estructural + métricas por ventana."""
    from apps.filings.models import IngestionBlock

    blocks_by_reason = list(
        IngestionBlock.objects.values("reason").annotate(count=Count("id")).order_by("-count")
    )
    now = timezone.now()
    return {
        "blocks_total": sum(b["count"] for b in blocks_by_reason),
        "blocks_by_reason": blocks_by_reason,
        **{
            window: _window_metrics(now - timedelta(days=days))
            for window, days in WINDOW_DAYS.items()
        },
    }
