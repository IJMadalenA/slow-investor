"""PANORAMA v2 (Fase 61): compositor read-only del panel de mando.

Bloques nuevos sobre el informe semanal: feed de SystemEvent (terminal),
salud de anclas Fase X, calendario 14d y runs de ingesta por día (sparkline).
Cero LLM, cero red: todo queries locales.
"""

from __future__ import annotations

import datetime as dt
from datetime import timedelta
from typing import Any

from django.utils import timezone

from apps.core.services.weekly_report import build_weekly_report
from apps.market.services.calendar import upcoming_events

EVENT_FEED_LIMIT = 40
SPARKLINE_DAYS = 7


def _event_feed() -> list[dict[str, Any]]:
    """Últimos SystemEvent — el equivalente honesto del event log.

    Excluye los ciclos EN VUELO o abandonados (mensajes marcadores): el
    evento es la finalización, no el arranque (auditoría 2026-10-19)."""
    from apps.core.models import SystemEvent

    rows = (
        SystemEvent.objects.select_related("company")
        .exclude(
            kind=SystemEvent.Kind.DISCOVERY_CYCLE,
            message__in=[
                "ciclo de descubrimiento iniciado",
                "ciclo de descubrimiento abandonado (proceso reiniciado)",
            ],
        )
        .order_by("-created_at")[:EVENT_FEED_LIMIT]
    )
    return [
        {
            "kind": row.kind,
            "ticker": row.company.ticker if row.company else None,
            "message": row.message,
            "at": timezone.localtime(row.created_at).strftime("%m-%d %H:%M"),
        }
        for row in rows
    ]


def _anchor_health() -> dict[str, Any]:
    """Salud del corpus de anclas (Fase X): sanas vs DATA_CORRUPTED."""
    from apps.fundamentals.models import ValuationFact

    total = ValuationFact.objects.count()
    corrupted = ValuationFact.objects.filter(model_used="DATA_CORRUPTED").count()
    healthy = total - corrupted
    return {
        "total": total,
        "healthy": healthy,
        "corrupted": corrupted,
        "healthy_pct": round(healthy / total * 100, 1) if total else None,
    }


def _runs_by_day() -> list[dict[str, Any]]:
    """Ingesta por día (7d): ok / failed / intercepciones BUDA — sparkline."""
    from apps.core.models import IngestionRun

    today = timezone.localdate()
    buckets: dict[Any, dict[str, int]] = {
        today - timedelta(days=i): {"ok": 0, "failed": 0, "corrupt": 0}
        for i in range(SPARKLINE_DAYS - 1, -1, -1)
    }
    week_ago = timezone.make_aware(
        dt.datetime.combine(today - timedelta(days=SPARKLINE_DAYS - 1), dt.time.min)
    )
    for run in IngestionRun.objects.filter(created_at__gte=week_ago):
        bucket = buckets.get(timezone.localtime(run.created_at).date())
        if bucket is None:
            continue
        if run.ok_steps == run.total_steps:
            bucket["ok"] += 1
        else:
            bucket["failed"] += 1
        bucket["corrupt"] += run.corrupt_rejections
    return [{"day": day.isoformat(), **counts} for day, counts in sorted(buckets.items())]


def _blocks() -> dict[str, Any]:
    """Bloqueos estructurales de ingesta (Fase 37.2): salud del embudo.

    Reusa el GROUP BY de build_report(); pct = barra relativa al máximo.
    """
    from apps.core.services.ingestion_telemetry import build_report

    report = build_report()
    rows_raw = sorted(report["blocks_by_reason"], key=lambda r: -r["count"])
    max_count = max((r["count"] for r in rows_raw), default=0)
    rows = [
        {
            "reason": r["reason"],
            "count": r["count"],
            "pct": round(r["count"] / max_count * 100, 1) if max_count else 0.0,
        }
        for r in rows_raw
    ]
    return {"total": report["blocks_total"], "rows": rows}


def build_panorama() -> dict[str, Any]:
    """Payload completo del panel PANORAMA (v2): digest + eventos + salud."""
    return {
        "report": build_weekly_report(),
        "calendar": upcoming_events(days_ahead=14),
        "events": _event_feed(),
        "anchors": _anchor_health(),
        "runs_7d": _runs_by_day(),
        "blocks": _blocks(),
    }
