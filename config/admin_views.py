"""Vista landing del admin — panorama clave del data engine.

Portada mixta (F51.2): consume el digest semanal (`build_weekly_report`) como
única fuente de datos — cartera (estrés F50), Tribunal 7d y salud de ingesta.
Cero lógica de negocio aquí: todo lo que se muestra ya lo calculan los services.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render

from apps.core.services.weekly_report import build_weekly_report
from apps.filings.models import Company, Filing
from apps.fundamentals.models import Statement
from apps.market.models import DailyPrice
from apps.supply_chain.models import Extraction

TEABLE_URL = "http://localhost:8081"


def _pl_cell(pct: float | None) -> dict[str, str]:
    """Celda P/L coloreada; None → guión apagado."""
    if pct is None:
        return {"content": "—", "class": "text-font-subtle"}
    return {
        "content": f"{pct:+.2f}%",
        "class": "font-semibold text-green-700" if pct >= 0 else "font-semibold text-red-600",
    }


def _portfolio_table(stress: dict[str, Any]) -> dict[str, Any]:
    """Tabla de estrés F50 lista para unfold/components/table.html."""
    headers = ["Ticker", "Precio", "P/L", "Valor $", "Peso", "Cap", "Headroom", "Altman", "Ancla"]
    rows: list[list[dict[str, str] | str]] = []
    for p in stress["positions"]:
        breached = p["max_weight_pct"] is not None and p["current_weight_pct"] > p["max_weight_pct"]
        weight_cell: dict[str, str] | str = (
            {"content": f"{p['current_weight_pct']}%", "class": "font-semibold text-red-600"}
            if breached
            else f"{p['current_weight_pct']}%"
        )
        zone = p["altman_zone"] or "—"
        zone_cell: dict[str, str] | str = (
            {"content": zone, "class": "font-semibold text-orange-700"}
            if zone == "distress"
            else zone
        )
        anchor = f"{p['upside_pct']:+.1f}%" if p["upside_pct"] is not None else "—"
        rows.append(
            [
                p["ticker"],
                str(p["price"]),
                _pl_cell(p["unrealized_pl_pct"]),
                f"{p['market_value']:,.0f}",
                weight_cell,
                f"{p['max_weight_pct']}%" if p["max_weight_pct"] is not None else "—",
                f"{p['headroom_pct']:+.2f}pp" if p["headroom_pct"] is not None else "—",
                zone_cell,
                anchor,
            ]
        )
    return {"headers": headers, "rows": rows}


def dashboard(request: HttpRequest) -> HttpResponse:
    report = build_weekly_report()
    stress = report["stress"]

    stats = {
        "companies": Company.objects.count(),
        "filings": Filing.objects.count(),
        "statements": Statement.objects.count(),
        "prices": DailyPrice.objects.count(),
        "extractions": Extraction.objects.count(),
    }

    anomalies: list[dict[str, str]] = (
        [
            {
                "icon": "⚠️",
                "text": f"{b['ticker']} sobre cap ({b['weight_pct']}% > {b['cap_pct']}%)",
                "class": "text-red-600",
            }
            for b in stress["breaches"]
        ]
        + [
            {
                "icon": "🚫",
                "text": f"{h['ticker']} con veredicto {h['verdict']}",
                "class": "text-red-600",
            }
            for h in stress["non_buy_holdings"]
        ]
        + [
            {"icon": "🚨", "text": f"{t} en zona Altman distress", "class": "text-orange-700"}
            for t in stress["distress_zones"]
        ]
        + [
            {
                "icon": "💎",
                "text": f"{c['ticker']} cheap (+{c['upside_pct']}% vs ancla)",
                "class": "text-green-700",
            }
            for c in stress["cheap_holdings"]
        ]
    )

    return render(
        request,
        "admin/dashboard.html",
        {
            "title": "Panorama",
            "stats": stats,
            "portfolio_table": _portfolio_table(stress),
            "totals": stress["totals"],
            "has_positions": bool(stress["positions"]),
            "anomalies": anomalies,
            "funnel": report["funnel"],
            "verdicts": report["verdicts"],
            "outcomes": report["outcomes"],
            "teable_url": TEABLE_URL,
            "teable_attrs": {"target": "_blank"},
        },
    )
