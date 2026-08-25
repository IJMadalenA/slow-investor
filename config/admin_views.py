"""Vista landing del admin — panorama clave del data engine.

Portada mixta (F51.2): consume el digest semanal (`build_weekly_report`) como
única fuente de datos — cartera (estrés F50), Tribunal 7d y salud de ingesta.
Cero lógica de negocio aquí: todo lo que se muestra ya lo calculan los services.

ponytail: cada carga ejecuta el pipeline completo (scorecard full-scan +
fair_value por posición, cache 24h compartida). Con <1k outcomes es instantáneo;
si la portada pesa, cachear el payload 5-15 min con django cache.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render

from apps.core.services.weekly_report import build_weekly_report
from apps.filings.models import Company, Filing
from apps.fundamentals.models import Statement
from apps.fundamentals.services.trends import quality_trends
from apps.market.models import DailyPrice
from apps.market.services.calendar import upcoming_events
from apps.market.services.radar import sector_rotation, sweep_compare
from apps.supply_chain.models import Extraction

TEABLE_URL = "http://localhost:8081"
SPARK_DAYS = 180
CALENDAR_DAYS_AHEAD = 45


def _trends_table(trends: list[dict[str, Any]]) -> dict[str, Any]:
    """Serie de calidad 52.1 lista para unfold/components/table.html."""
    headers = ["Periodo", "Revenue", "Net income", "Piotroski F", "Altman Z", "Zona"]
    rows: list[list[dict[str, str] | str]] = []
    for t in reversed(trends):
        revenue = f"{t['revenue']:,.0f}" if t["revenue"] is not None else "—"
        net_income = f"{t['net_income']:,.0f}" if t["net_income"] is not None else "—"
        zone = t["altman_zone"] or "—"
        rows.append(
            [
                str(t["period_end"]),
                revenue,
                net_income,
                str(t["piotroski_f_score"]) if t["piotroski_f_score"] is not None else "—",
                str(t["altman_z_score"]) if t["altman_z_score"] is not None else "—",
                {"content": zone, "class": "text-orange-700"} if zone == "distress" else zone,
            ]
        )
    return {"headers": headers, "rows": rows}


def _fmt(value: Any, suffix: str = "") -> str:
    return "—" if value is None else f"{value}{suffix}"


def radar_view(request: HttpRequest) -> HttpResponse:
    """Radar (F52): comparador de candidatos + rotación sectorial del sweep."""
    compare = sweep_compare(days=7, limit=12)
    rotation = sector_rotation(months=6)

    compare_table = {
        "headers": ["Ticker", "Sector", "Sweep", "P/E", "EV/EBITDA", "FCF yield"],
        "rows": [
            [
                c["ticker"],
                c["sector"],
                c["swept_at"],
                _fmt(c["pe"]),
                _fmt(c["ev_ebitda"]),
                _fmt(c["fcf_yield_pct"], "%"),
            ]
            for c in compare
        ],
    }
    rotation_sectors = sorted({s for w in rotation["weeks"] for s in w["sectors"]})
    rotation_table = {
        "headers": ["Semana", *rotation_sectors],
        "rows": [
            [
                w["week"],
                *(str(w["sectors"].get(sector, 0)) for sector in rotation_sectors),
            ]
            for w in rotation["weeks"]
        ],
    }

    return render(
        request,
        "admin/radar.html",
        {
            "title": "Radar",
            "compare_table": compare_table,
            "has_compare": bool(compare),
            "rotation_table": rotation_table,
            "has_rotation": bool(rotation["weeks"]),
        },
    )


def calendar_view(request: HttpRequest) -> HttpResponse:
    """Calendario (F52): ex-dividendos proyectados y ventanas de filing."""
    events = upcoming_events(days_ahead=CALENDAR_DAYS_AHEAD)

    dividends_table = {
        "headers": ["Ticker", "Ex-div estimado", "Gap anual", "Último real", "Posición"],
        "rows": [
            [
                e["ticker"],
                e["estimated_ex_date"],
                _fmt(e["median_annual_gap_days"], "d"),
                e["last_actual_ex_date"],
                {"content": "sí", "class": "font-semibold"} if e["has_position"] else "watchlist",
            ]
            for e in events["dividends"]
        ],
    }
    filings_table = {
        "headers": ["Ticker", "Form", "Ventana estimada", "Último filing"],
        "rows": [
            [
                f["ticker"],
                f["form_type"],
                f"{f['expected_window_start']} → {f['expected_window_end']}",
                _fmt(f["last_filing_date"]),
            ]
            for f in events["filings"]
        ],
    }

    return render(
        request,
        "admin/calendar.html",
        {
            "title": "Calendario",
            "days_ahead": CALENDAR_DAYS_AHEAD,
            "dividends_table": dividends_table,
            "has_dividends": bool(events["dividends"]),
            "filings_table": filings_table,
            "has_filings": bool(events["filings"]),
        },
    )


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


def _sparkline_svg(closes: list[float], anchor: float | None) -> str:
    """Sparkline server-side: polyline de cierres + línea punteada del ancla.

    El ancla entra en la escala (lo/hi), así siempre es visible aunque el
    precio actual esté lejos de su valor justo.
    """
    if len(closes) < 2:
        return ""
    width, height = 600, 120
    values = closes + ([anchor] if anchor is not None else [])
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0

    def xy(i: int) -> str:
        x = i / (len(closes) - 1) * width
        y = height - (closes[i] - lo) / span * height
        return f"{x:.1f},{y:.1f}"

    points = " ".join(xy(i) for i in range(len(closes)))
    parts = [
        (
            f'<svg viewBox="0 0 {width} {height}" class="w-full h-auto" '
            'role="img" aria-label="sparkline de precios">'
        ),
        f'<polyline fill="none" stroke="#2563eb" stroke-width="2" points="{points}"/>',
    ]
    if anchor is not None:
        ay = height - (anchor - lo) / span * height
        parts.append(
            f'<line x1="0" y1="{ay:.1f}" x2="{width}" y2="{ay:.1f}" '
            'stroke="#f59e0b" stroke-width="1.5" stroke-dasharray="4 4"/>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _kv_pairs(section: Any) -> list[tuple[str, str]]:
    """Sección dict → pares clave/valor renderizables (sin Nones ni anidados)."""
    if not isinstance(section, dict):
        return []
    pairs: list[tuple[str, str]] = []
    for key, value in section.items():
        if value is None or isinstance(value, (dict, list)):
            continue
        if isinstance(value, float):
            pairs.append((key.replace("_", " "), f"{value:,.4g}"))
        else:
            pairs.append((key.replace("_", " "), str(value)))
    return pairs


def company_detail(request: HttpRequest, ticker: str) -> HttpResponse:
    """Panorama de una empresa: brief F46 por secciones + sparkline con ancla."""
    from apps.core.services.brief import company_brief

    symbol = ticker.strip().upper()
    company = get_object_or_404(Company, ticker=symbol)
    brief = company_brief(symbol)
    closes = [
        float(row["close"])
        for row in DailyPrice.objects.filter(company=company, close__isnull=False)
        .order_by("-trade_date")
        .values("close")[:SPARK_DAYS]
    ][::-1]
    fair_value = brief.get("fair_value") or {}
    verdict = brief.get("verdict") or {}
    proposal = brief.get("proposal") or {}
    trends = quality_trends(symbol)

    return render(
        request,
        "admin/company_detail.html",
        {
            "title": f"{symbol} — {company.name or 'empresa'}",
            "ticker": symbol,
            "company": company,
            "verdict": verdict,
            "scoring_pairs": _kv_pairs(brief.get("scoring")),
            "ratios_pairs": _kv_pairs(brief.get("ratios")),
            "valuation_pairs": _kv_pairs(brief.get("valuation")),
            "dividend_pairs": _kv_pairs(brief.get("dividends")),
            "insiders": brief.get("insiders") or {},
            "insider_recent": (brief.get("insiders") or {}).get("recent", [])[:5],
            "outcome_stats": brief.get("outcome_stats"),
            "proposal_warnings": proposal.get("warnings", []),
            "proposal_pairs": _kv_pairs({k: v for k, v in proposal.items() if k != "warnings"}),
            "fair_price": fair_value.get("fair_price"),
            "upside_pct": fair_value.get("upside_pct"),
            "sparkline": _sparkline_svg(closes, fair_value.get("fair_price")),
            "has_chart": len(closes) >= 2,
            "trends_table": _trends_table(trends),
            "has_trends": bool(trends),
            "quant_context": [c for c in brief.get("quant_context", []) if c],
            "rationale_max_chars": 300,
        },
    )
