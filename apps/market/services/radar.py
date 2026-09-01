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

from apps.fundamentals.models import ValuationFact
from apps.market.models import DailyPrice, SweepSurvivor
from apps.market.services.fair_value import quick_metrics, sector_key

# Guardianes del ranking CAZA (Fase X, drill certificado): mcap implícito
# plausible y descuento sanable (fv dentro de [0.05x, 20x] del precio).
MCAP_FLOOR = 5e6
MCAP_CEIL = 5e12
FV_MIN_X = 0.05
FV_MAX_X = 20.0
USD_CURRENCIES = ("USD", "US$", "$")


def anchor_candidates(limit: int = 12) -> list[dict[str, Any]]:
    """Top de anclas sanas certificadas (Fase X): el universo real de caza.

    Ranking P/FV ascendente (más baratas primero) sobre ValuationFact con los
    guardianes de saneamiento aplicados en lectura: moneda USD (sin ratio
    verificado no hay comparabilidad), mcap implícito en rango físico y
    descuento sanable. Purgadas (fair_value NULL) excluidas por filtro.
    # ponytail: dict de precios en memoria (~674k filas, <1s); si algún día
    # pesa, tabla materializada o cache por render.
    """
    prices = {
        row["company_id"]: row["close"]
        for row in DailyPrice.objects.values("company_id", "close").order_by("trade_date")
        if row["close"]
    }
    seen: set[int] = set()
    candidates: list[dict[str, Any]] = []
    facts = (
        ValuationFact.objects.filter(fair_value__isnull=False)
        .order_by("company_id", "-period_end")
        .values(
            "company_id",
            "fair_value",
            "shares_outstanding_diluted",
            "currency",
            "period_end",
            "model_used",
            "company__ticker",
            "company__sic",
        )
    )
    for fact in facts:
        company_id = fact["company_id"]
        if company_id in seen:
            continue
        seen.add(company_id)
        price = prices.get(company_id)
        if not price:
            continue
        if (fact["currency"] or "").upper() not in USD_CURRENCIES:
            continue
        if fact["shares_outstanding_diluted"] is None:
            continue
        fv = float(fact["fair_value"])
        shares = float(fact["shares_outstanding_diluted"])
        implied_mcap = shares * fv
        if implied_mcap < MCAP_FLOOR or implied_mcap > MCAP_CEIL:
            continue
        if fv > price * FV_MAX_X or fv < price * FV_MIN_X:
            continue
        sic = (fact["company__sic"] or "").strip()
        candidates.append(
            {
                "ticker": fact["company__ticker"],
                "sector": sic[:2] if len(sic) >= 2 else "unknown",
                "price": round(float(price), 2),
                "fair_value": round(fv, 2),
                "ratio": round(price / fv, 2),
                "upside_pct": round((fv / price - 1) * 100, 1),
                "period_end": str(fact["period_end"]),
                "model_used": fact["model_used"],
            }
        )
    candidates.sort(key=lambda c: c["ratio"])
    return candidates[:limit]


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
