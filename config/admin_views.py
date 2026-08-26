"""Vista landing del admin — panorama clave del data engine.

Portada mixta (F51.2): consume el digest semanal (`build_weekly_report`) como
única fuente de datos — cartera (estrés F50), Tribunal 7d y salud de ingesta.
Cero lógica de negocio aquí: todo lo que se muestra ya lo calculan los services.

ponytail: cada carga ejecuta el pipeline completo (scorecard full-scan +
fair_value por posición, cache 24h compartida). Con <1k outcomes es instantáneo;
si la portada pesa, cachear el payload 5-15 min con django cache.
"""

from __future__ import annotations

import logging
import math
import time
from datetime import date
from typing import Any

from django.contrib import admin
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.html import format_html

from apps.core.services.evaluation import EvaluationError, StructuralBlockError, evaluate_now
from apps.core.services.weekly_report import build_weekly_report
from apps.filings.models import Company, Filing
from apps.fundamentals.models import Statement
from apps.fundamentals.services.trends import quality_trends
from apps.market.models import DailyPrice
from apps.market.services.calendar import upcoming_events
from apps.market.services.radar import sector_rotation, sweep_compare
from apps.supply_chain.models import Extraction

logger = logging.getLogger(__name__)

TEABLE_URL = "http://localhost:8081"
SPARK_DAYS = 180
CALENDAR_DAYS_AHEAD = 45

VERDICT_BADGE_CLASS = {
    "STRONG_BUY": "bg-green-700",
    "BUY": "bg-green-700",
    "SPECULATIVE_BUY": "bg-cyan-700",
    "WEAK_SELL": "bg-orange-700",
    "SELL": "bg-red-600",
    "TOXIC": "bg-red-800",
}


def _ctx(request: HttpRequest, **extra: Any) -> dict[str, Any]:
    """Contexto unfold (theme, sidebar, branding, permisos) para páginas custom."""
    return {**admin.site.each_context(request), **extra}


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
        _ctx(
            request,
            title="Radar",
            compare_table=compare_table,
            has_compare=bool(compare),
            rotation_table=rotation_table,
            has_rotation=bool(rotation["weeks"]),
        ),
    )


def calendar_view(request: HttpRequest) -> HttpResponse:
    """Calendario (F52): ex-dividendos proyectados y ventanas de filing."""
    events = upcoming_events(days_ahead=CALENDAR_DAYS_AHEAD)

    today = date.today()
    next_filing = None
    for f in events["filings"]:
        start = f["expected_window_start"]
        if isinstance(start, str):
            start = date.fromisoformat(start)
        if start >= today:
            next_filing = {**f, "days_until": (start - today).days}
            break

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
        _ctx(
            request,
            title="Calendario",
            days_ahead=CALENDAR_DAYS_AHEAD,
            next_filing=next_filing,
            dividends_table=dividends_table,
            has_dividends=bool(events["dividends"]),
            filings_table=filings_table,
            has_filings=bool(events["filings"]),
        ),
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
                "tag": "CAP",
                "text": f"{b['ticker']} sobre cap ({b['weight_pct']}% > {b['cap_pct']}%)",
            }
            for b in stress["breaches"]
        ]
        + [
            {
                "tag": "VERDICT",
                "text": f"{h['ticker']} con veredicto {h['verdict']}",
            }
            for h in stress["non_buy_holdings"]
        ]
        + [
            {"tag": "ALTMAN", "text": f"{t} en zona Altman distress"}
            for t in stress["distress_zones"]
        ]
        + [
            {
                "tag": "CHEAP",
                "text": f"{c['ticker']} cheap (+{c['upside_pct']}% vs ancla)",
            }
            for c in stress["cheap_holdings"]
        ]
    )

    funnel = report["funnel"]
    verdicts = report["verdicts"]
    outcomes = report["outcomes"]
    totals = stress["totals"]

    by_level = verdicts["by_level"]
    verdict_bars = _verdict_columns_svg(by_level)
    top_holding = stress["positions"][0] if stress["positions"] else None

    pl_pct = totals["unrealized_pl_pct"]
    if (pl_pct is not None and pl_pct <= -25) or len(stress["breaches"]) >= 2:
        ui_state = "critical"
    elif stress["breaches"] or stress["distress_zones"]:
        ui_state = "alert"
    elif anomalies:
        ui_state = "caution"
    else:
        ui_state = "nominal"

    by_source = report.get("scorecard_by_source") or {}
    magi_rows = sorted(
        ((src, d) for src, d in by_source.items() if d.get("n")),
        key=lambda kv: -kv[1]["n"],
    )[:3]
    magi_sources = [
        {
            "name": src,
            "n": d["n"],
            "hits": d["hits"],
            "hit_rate_pct": d["hit_rate_pct"],
            "median_alpha_pct": d["median_alpha_pct"],
            "status": (
                "accepted"
                if d["hit_rate_pct"] is not None and d["hit_rate_pct"] >= 50
                else "rejected"
                if d["hit_rate_pct"] is not None
                else "standby"
            ),
        }
        for src, d in magi_rows
    ]

    return render(
        request,
        "admin/dashboard.html",
        _ctx(
            request,
            title="Panorama",
            stats=stats,
            portfolio_table=_portfolio_table(stress),
            totals=totals,
            has_positions=bool(stress["positions"]),
            anomalies=anomalies,
            funnel=funnel,
            verdicts=verdicts,
            outcomes=outcomes,
            funnel_gauge=gauge_svg(
                funnel["ok_pct"],
                label="FUNNEL 7D OK",
                color="cyan",
                threshold=90,
                below_is_bad=True,
                wobble=True,
            ),
            hitrate_gauge=gauge_svg(
                outcomes["global_hit_rate_pct"],
                label="TRIBUNAL HIT RATE",
                color="green",
                threshold=50,
                below_is_bad=True,
                wobble=True,
            ),
            pl_gauge=gauge_svg(
                totals["unrealized_pl_pct"],
                label="PORTFOLIO P/L",
                color="orange",
                vmin=-50,
                vmax=100,
                wobble=True,
            ),
            verdict_bars=verdict_bars,
            top_holding=top_holding,
            ui_state=ui_state,
            magi_sources=magi_sources,
            has_magi=bool(magi_sources),
            teable_url=TEABLE_URL,
            teable_attrs={"target": "_blank"},
        ),
    )


GAUGE_COLORS = {
    "cyan": "#00FFFF",
    "green": "#00FF00",
    "orange": "#FF9900",
    "red": "#FF0000",
    "magenta": "#FF00FF",
}


def _arc_path(start_deg: float, end_deg: float) -> str:
    """Arco del gauge (geometría de @mdrbx/nerv-ui Gauge.tsx)."""
    cx, cy, r = 50, 44, 31

    def xy(deg: float) -> tuple[float, float]:
        rad = math.radians(deg)
        return round(cx + r * math.cos(rad), 2), round(cy + r * math.sin(rad), 2)

    x1, y1 = xy(start_deg)
    x2, y2 = xy(end_deg)
    large = 1 if (end_deg - start_deg) > 180 else 0
    return f"M {x1} {y1} A {r} {r} 0 {large} 1 {x2} {y2}"


def gauge_svg(
    value: float | None,
    *,
    label: str = "",
    unit: str = "%",
    color: str = "cyan",
    vmin: float = 0,
    vmax: float = 100,
    threshold: float | None = None,
    below_is_bad: bool = False,
    size: int = 160,
    show_ticks: bool = True,
    wobble: bool = False,
) -> str:
    """Gauge de aguja server-side — puerto del Gauge needle de nerv-ui.

    Arco 220° (start 160°), 13 ticks, aguja, caja de valor. Si el valor
    cruza el threshold (arriba, o abajo con below_is_bad) todo el gauge
    pasa a rojo. None → "" (el template decide con sus flags has_*).

    `wobble=True` activa la deriva de volocímetro vía nerv_waveform.js:
    el JS posiciona la aguja desde data-value/data-vmin/data-vmax y le
    aplica una oscilación suave alrededor del ángulo base.
    """
    if value is None:
        return ""
    span = max(1.0, vmax - vmin)
    pct = max(0.0, min(1.0, (value - vmin) / span))
    breach = threshold is not None and (value < threshold if below_is_bad else value > threshold)
    stroke = "#FF0000" if breach else GAUGE_COLORS.get(color, GAUGE_COLORS["cyan"])

    start_deg, sweep = 160.0, 220.0
    end_deg = start_deg + sweep
    value_deg = start_deg + pct * sweep
    cx, cy, r = 50, 44, 31

    def xy(deg: float, radius: float = r) -> tuple[float, float]:
        rad = math.radians(deg)
        return round(cx + radius * math.cos(rad), 2), round(cy + radius * math.sin(rad), 2)

    parts = [
        f'<div class="nerv-gauge" data-value="{round(float(value), 1)}" '
        f'data-vmin="{round(vmin, 1)}" data-vmax="{round(vmax, 1)}"'
        f'{" data-wobble" if wobble else ""} style="width:{size}px">'
        f'<svg viewBox="0 0 100 78" width="{size}" height="{round(size * 0.78)}" '
        'role="img" aria-label="gauge" class="nerv-gauge__svg">',
        '<rect x="10" y="8" width="80" height="60" fill="none" '
        'stroke="rgba(224,224,224,0.08)" stroke-width="1"/>',
        f'<path d="{_arc_path(start_deg, end_deg)}" fill="none" '
        'stroke="rgba(255,255,255,0.06)" stroke-width="6" stroke-linecap="square"/>',
    ]
    if threshold is not None:
        t_deg = start_deg + ((threshold - vmin) / span) * sweep
        parts.append(
            f'<path d="{_arc_path(t_deg, end_deg)}" fill="none" '
            'stroke="rgba(255,0,0,0.12)" stroke-width="6" stroke-linecap="square"/>'
        )
    parts.append(
        f'<path d="{_arc_path(start_deg, max(start_deg + 0.1, value_deg))}" fill="none" '
        f'stroke="{stroke}" stroke-width="4" stroke-linecap="square"/>'
    )
    if show_ticks:
        for i in range(13):
            major = i % 3 == 0
            angle = start_deg + (i / 12) * sweep
            xi, yi = xy(angle, r - 6 if major else r - 3)
            xo, yo = xy(angle)
            width_tick = "1" if major else "0.6"
            alpha = "0.34" if major else "0.16"
            parts.append(
                f'<line x1="{xi}" y1="{yi}" x2="{xo}" y2="{yo}" '
                f'stroke="rgba(255,255,255,{alpha})" stroke-width="{width_tick}"/>'
            )
    nx, ny = xy(value_deg)
    # La línea ya apunta al ángulo correcto; el JS de wobble (si activo) la
    # posiciona con rotate(base+osc). Sin wobble, estática y exacta.
    parts += [
        f'<line class="needle" x1="{cx}" y1="{cy}" x2="{nx}" y2="{ny}" '
        f'stroke="{stroke}" stroke-width="1.25" stroke-linecap="square"/>'
        f'<circle cx="{cx}" cy="{cy}" r="2" fill="{stroke}"/>'
        f'<circle cx="{cx}" cy="{cy}" r="0.8" fill="#000"/>'
        f'<text x="18" y="57" fill="rgba(224,224,224,0.42)" font-size="5" '
        f'font-family="monospace">{round(vmin)}</text>',
        f'<text x="78" y="57" fill="rgba(224,224,224,0.42)" font-size="5" '
        f'font-family="monospace">{round(vmax)}</text>',
        '<rect x="22" y="57" width="56" height="16" fill="black" '
        f'stroke="{stroke}" stroke-width="1"/>'
        f'<text x="{cx}" y="68.5" text-anchor="middle" fill="{stroke}" font-size="11" '
        f'letter-spacing="0.8" font-family="monospace" font-weight="bold">'
        f"{round(value)}{unit}</text>",
        "</svg>",
    ]
    if label:
        parts.append(f'<span class="nerv-gauge__label">{label}</span>')
    parts.append("</div>")
    return "".join(parts)


def _verdict_columns_svg(by_level: dict[str, int]) -> str:
    """Columnas del Tribunal con alturas reales (representan counts).

    Una columna por nivel presente, hatched fill, glow que respira vía
    CSS (.vbar). Los números encima son el valor exacto.
    """
    colors = {
        "STRONG_BUY": "#00FF00",
        "BUY": "#39FF14",
        "SPECULATIVE_BUY": "#00FFFF",
        "WEAK_SELL": "#FFAA00",
        "SELL": "#FF2B1D",
        "TOXIC": "#FF00FF",
    }
    short = {
        "STRONG_BUY": "S.BUY",
        "BUY": "BUY",
        "SPECULATIVE_BUY": "SPEC",
        "WEAK_SELL": "W.SELL",
        "SELL": "SELL",
        "TOXIC": "TOXIC",
    }
    present = [lv for lv in colors if by_level.get(lv)]
    if not present:
        return ""
    vmax = max(by_level[lv] for lv in present)

    width, height, chart_h = 360, 120, 88
    slot = width / len(present)
    bar_w = min(72.0, slot - 18)
    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        'role="img" aria-label="verdict columns" class="vbars-svg">'
        '<rect x="0.5" y="0.5" width="359" height="119" fill="none" '
        'stroke="rgba(224,224,224,0.08)" stroke-width="1"/>'
        f'<line x1="0" y1="{chart_h}" x2="{width}" y2="{chart_h}" '
        'stroke="rgba(224,224,224,0.15)" stroke-width="1"/>'
    ]
    for i, lv in enumerate(present):
        count = by_level[lv]
        h = max(6.0, count / vmax * (chart_h - 24))
        x = round(i * slot + (slot - bar_w) / 2, 1)
        y = round(chart_h - h, 1)
        cx = round(i * slot + slot / 2, 1)
        parts.append(
            f'<g class="vbar" style="animation-delay:{round(i * 0.45, 2)}s">'
            f'<rect x="{x}" y="{y}" width="{round(bar_w, 1)}" height="{round(h, 1)}" '
            f'fill="{colors[lv]}" fill-opacity="0.78" stroke="{colors[lv]}" stroke-width="1"/>'
            f'<text x="{cx}" y="{round(y - 5, 1)}" text-anchor="middle" fill="{colors[lv]}" '
            f'font-size="13" font-weight="bold" font-family="monospace">{count}</text>'
            f'<text x="{cx}" y="{height - 8}" text-anchor="middle" fill="rgba(224,224,224,0.42)" '
            f'font-size="8" font-family="monospace">{short[lv]}</text>'
            "</g>"
        )
    parts.append("</svg>")
    return "".join(parts)


def bars_svg(
    values: list[float | None],
    *,
    labels: list[str] | None = None,
    width: int = 600,
    height: int = 120,
    color: str = "#00FF00",
    anchor: float | None = None,
) -> str:
    """Barras verticales server-side, estilo instrumental NERV.

    Base 0, alto proporcional al máximo, marco hairline, labels opcionales
    bajo el eje y línea de ancla punteada naranja opcional.
    """
    clean = [float(v) if v is not None else 0.0 for v in values]
    if not clean:
        return ""
    vmax = max(clean) or 1.0
    slot = width / len(clean)
    bar_w = max(1.0, slot - 2)
    chart_h = height - (14 if labels else 4)
    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        'role="img" aria-label="bars" class="nerv-bars__svg">',
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" fill="none" '
        'stroke="rgba(224,224,224,0.08)" stroke-width="1"/>',
    ]
    if anchor is not None:
        ay = round(chart_h - (anchor / vmax) * chart_h, 1)
        parts.append(
            f'<line x1="0" y1="{ay}" x2="{width}" y2="{ay}" stroke="#FF9900" '
            'stroke-width="1.5" stroke-dasharray="4 4"/>'
        )
    for i, v in enumerate(clean):
        h = round((v / vmax) * chart_h, 1)
        x = round(i * slot + 1, 1)
        parts.append(
            f'<rect x="{x}" y="{chart_h - h}" width="{round(bar_w, 1)}" height="{h}" '
            f'fill="{color}"/>'
        )
    if labels:
        for i, text in enumerate(labels):
            x = round(i * slot + slot / 2, 1)
            parts.append(
                f'<text x="{x}" y="{height - 3}" text-anchor="middle" '
                'fill="rgba(224,224,224,0.42)" font-size="8" '
                f'font-family="monospace">{text}</text>'
            )
    parts.append("</svg>")
    return "".join(parts)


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
    latest = trends[-1] if trends else {}

    verdict_level = verdict.get("verdict") or ""
    z_score = latest.get("altman_z_score")
    if verdict_level == "TOXIC" or (z_score is not None and z_score <= 1.1):
        ui_state = "critical"
    elif "SELL" in verdict_level or (z_score is not None and z_score < 1.81):
        ui_state = "alert"
    elif proposal.get("warnings"):
        ui_state = "caution"
    else:
        ui_state = "nominal"

    magi_labels = ["SECTOR PROFILE", "INSIDER", "DIVIDEND"]
    quant_ctx = brief.get("quant_context") or []
    magi_notes = [
        {"name": label, "text": text}
        for label, text in zip(magi_labels, quant_ctx, strict=False)
        if text
    ]

    return render(
        request,
        "admin/company_detail.html",
        _ctx(
            request,
            title=f"{symbol} — {company.name or 'empresa'}",
            ticker=symbol,
            company=company,
            verdict=verdict,
            scoring_pairs=_kv_pairs(brief.get("scoring")),
            ratios_pairs=_kv_pairs(brief.get("ratios")),
            valuation_pairs=_kv_pairs(brief.get("valuation")),
            dividend_pairs=_kv_pairs(brief.get("dividends")),
            insiders=brief.get("insiders") or {},
            insider_recent=(brief.get("insiders") or {}).get("recent", [])[:5],
            outcome_stats=brief.get("outcome_stats"),
            proposal_warnings=proposal.get("warnings", []),
            proposal_pairs=_kv_pairs({k: v for k, v in proposal.items() if k != "warnings"}),
            fair_price=fair_value.get("fair_price"),
            upside_pct=fair_value.get("upside_pct"),
            sparkline=_sparkline_svg(closes, fair_value.get("fair_price")),
            has_chart=len(closes) >= 2,
            trends_table=_trends_table(trends),
            has_trends=bool(trends),
            piotroski_gauge=gauge_svg(
                latest.get("piotroski_f_score"),
                label="PIOTROSKI F",
                unit="",
                vmin=0,
                vmax=9,
                color="cyan",
                threshold=3,
                below_is_bad=True,
            ),
            altman_gauge=gauge_svg(
                latest.get("altman_z_score"),
                label="ALTMAN Z",
                unit="",
                vmin=0,
                vmax=8,
                color="green",
                threshold=1.81,
                below_is_bad=True,
            ),
            upside_gauge=gauge_svg(
                fair_value.get("upside_pct"),
                label="UPSIDE VS ANCLA",
                color="orange",
                vmin=-50,
                vmax=100,
                threshold=0,
            ),
            ui_state=ui_state,
            magi_notes=magi_notes,
            quant_context=[c for c in brief.get("quant_context", []) if c],
            rationale_max_chars=300,
        ),
    )


def _recent_verdicts_table(limit: int = 8) -> dict[str, Any]:
    from apps.supply_chain.models import TribunalVerdict

    rows = TribunalVerdict.objects.select_related("company").order_by("-created_at")[:limit]
    headers = ["Ticker", "Veredicto", "Fuente", "Fecha"]
    body: list[list[dict[str, str] | str]] = []
    for v in rows:
        verdict_cell = {
            "content": v.verdict,
            "class": "font-semibold text-green-700"
            if "BUY" in v.verdict and "SELL" not in v.verdict
            else "font-semibold text-red-600",
        }
        body.append(
            [
                v.company.ticker,
                verdict_cell,
                v.source,
                timezone.localtime(v.created_at).strftime("%Y-%m-%d %H:%M"),
                format_html('<a href="/admin/evaluate/?verdict={}">REPLAY ▶</a>', v.pk),
            ]
        )
    return {"headers": headers, "rows": body}


MAGI_REPLAY_ROLES = (
    ("MELCHIOR-1", "QUANT ANALYST"),
    ("BALTHASAR-2", "ENTORNO · SUPPLY + GEOPOLÍTICO"),
    ("CASPER-3", "RESUMEN DE DECISIÓN"),
)


def _replay_result(verdict_pk: str) -> dict[str, Any] | None:
    """Ceremonia estática desde una fila histórica del Tribunal (F53.A-bis)."""
    from uuid import UUID

    from apps.core.services.evaluation import _split_report
    from apps.supply_chain.models import TribunalVerdict

    try:
        row = TribunalVerdict.objects.select_related("company").get(pk=UUID(verdict_pk))
    except (TribunalVerdict.DoesNotExist, ValueError, AttributeError):
        return None

    conclusion_lines = (
        _split_report(row.conclusion)
        if row.conclusion
        else ["FALLBACK — evaluación previa sin nodo de conclusión", row.rationale]
    )
    module_reports = {
        "QUANT ANALYST": [
            *["OBJETIVO: " + (row.company.name or row.company.ticker)],
            *[line.strip() for line in row.rationale.splitlines() if line.strip()][:5],
        ],
        "ENTORNO · SUPPLY + GEOPOLÍTICO": [
            *_split_report(row.supply_report)[:5],
            "--- GEO ---",
            *_split_report(row.geopolitical_report)[:5],
        ],
        "RESUMEN DE DECISIÓN": conclusion_lines,
    }
    session_ts = timezone.localtime(row.created_at).strftime("%Y%m%d-%H%M")
    return {
        "ticker": row.company.ticker,
        "company_name": row.company.name or row.company.ticker,
        "verdict": row.verdict,
        "rationale": row.rationale,
        "conclusion": "\n".join(conclusion_lines),
        "model": row.model or "—",
        "estimated_cost": float(row.estimated_cost) if row.estimated_cost is not None else None,
        "verdict_pk": str(row.pk),
        "session_id": session_ts,
        "modules": [
            {"codename": codename, "role": role, "lines": module_reports[role]}
            for codename, role in MAGI_REPLAY_ROLES
        ],
    }


def evaluate_view(request: HttpRequest) -> HttpResponse:
    """Vista MAGI (F53.A): lanza el Tribunal síncronamente y reproduce la
    deliberación con replay typewriter. `?verdict=<pk>` re-muestra una
    ejecución histórica en modo REPLAY (estático desde TribunalVerdict)."""
    import random

    context: dict[str, Any] = {
        "title": "Evaluar",
        "result": None,
        "replay": False,
        "error_line": None,
        "recent_table": _recent_verdicts_table(),
        "eval_cost_hint": "~$0.004-0.008 · Tribunal 5 roles LLM · espera 1-5 min",
    }

    replay_pk = (request.GET.get("verdict") or "").strip()
    if replay_pk:
        context["result"] = _replay_result(replay_pk)
        context["replay"] = True
        if not context["result"]:
            context["error_line"] = "ERR // EJECUCIÓN NO ENCONTRADA EN MEMORIA"

    if request.method == "POST":
        ticker = (request.POST.get("ticker") or "").strip()
        start_ns = time.perf_counter_ns()
        try:
            context["result"] = evaluate_now(ticker)
        except StructuralBlockError as exc:
            context["error_line"] = f"ERR // DEFECTO ESTRUCTURAL — {exc}"
        except EvaluationError as exc:
            context["error_line"] = f"ERR // {exc}"
        except Exception:
            logger.exception("evaluate view falló para %r", ticker)
            context["error_line"] = "ERR // FALLO INESPERADO DEL SISTEMA — revisa logs del servidor"
        elapsed_ms = (time.perf_counter_ns() - start_ns) // 1_000_000
        context["elapsed_ms"] = elapsed_ms
        if context["result"]:
            result = context["result"]
            result["verdict_class"] = VERDICT_BADGE_CLASS.get(result["verdict"], "bg-orange-700")
            result["session_id"] = f"{random.randint(0x1000, 0xFFFF):04X}"

    return render(request, "admin/evaluate.html", _ctx(request, **context))
