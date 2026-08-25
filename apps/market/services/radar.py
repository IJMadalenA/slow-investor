"""Radar (Fase 52): comparador de candidatos y rotación sectorial del sweep.

Composición pura sobre SweepSurvivor y quick_metrics existentes — cero red,
cero modelos nuevos. El radar semántico encuentra joyas; estas herramientas
las ponen lado a lado y muestran hacia qué sectores se está moviendo la caza.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.db.models import F
from django.utils import timezone

from apps.market.models import SweepSurvivor
from apps.market.services.fair_value import quick_metrics, sector_key


def sweep_compare(days: int = 7, limit: int = 12) -> list[dict[str, Any]]:
    """Últimos supervivientes del firewall ordenados por fcf_yield, con métricas
    rápidas (P/E, EV/EBITDA, FCF yield) para compararlos de un vistazo."""
    since = (timezone.now() - timedelta(days=days)).date()
    # nulls_last: en Postgres, DESC pone NULLs primero y un candidato sin
    # statements encabezaría la lista sin métricas que mostrar.
    rows = (
        SweepSurvivor.objects.filter(swept_at__gte=since)
        .select_related("company")
        .order_by("-swept_at", F("fcf_yield").desc(nulls_last=True))[:limit]
    )
    candidates: list[dict[str, Any]] = []
    for row in rows:
        metrics = quick_metrics(row.company)
        pe = metrics.get("pe")
        ev_ebitda = metrics.get("ev_to_ebitda")
        fcf_yield = metrics.get("fcf_yield")
        candidates.append(
            {
                "ticker": row.company.ticker,
                "swept_at": str(row.swept_at),
                "sector": sector_key(row.company),
                "pe": round(pe, 2) if pe is not None else None,
                "ev_ebitda": round(ev_ebitda, 2) if ev_ebitda is not None else None,
                "fcf_yield_pct": round(fcf_yield * 100, 1) if fcf_yield is not None else None,
                "debt_to_equity": row.debt_to_equity,
            }
        )
    return candidates


def sector_rotation(months: int = 6) -> dict[str, list[dict[str, Any]]]:
    """Conteo de joyas por sector (SIC-2) agrupado por semana ISO del sweep.

    Devuelve {"weeks": [{week, sectors: {sector: n}, total: n}]} ascendente —
    la deriva de la caza: hacia qué sectores apunta el radar.
    """
    from django.db.models import Count

    since = (timezone.now() - timedelta(days=max(months, 1) * 30)).date()
    # order_by() limpia el Meta.ordering (-fcf_yield): sin él, Django añade
    # fcf_yield al GROUP BY y parte cada grupo en filas unitarias.
    rows = (
        SweepSurvivor.objects.filter(swept_at__gte=since)
        .values("swept_at", "company__sic")
        .annotate(n=Count("id"))
        .order_by()
    )
    weeks: dict[str, dict[str, int]] = {}
    for row in rows:
        swept = row["swept_at"]
        iso_year, iso_week, _ = swept.isocalendar()
        week_label = f"{iso_year}-W{iso_week:02d}"
        sector = (row["company__sic"] or "")[:2] or "unknown"
        bucket = weeks.setdefault(week_label, {})
        bucket[sector] = bucket.get(sector, 0) + row["n"]
    return {
        "weeks": [
            {
                "week": week,
                "sectors": sectors,
                "total": sum(sectors.values()),
            }
            for week, sectors in sorted(weeks.items())
        ]
    }
