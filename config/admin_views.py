"""Vista landing del admin — panorama clave del data engine.

Portada mixta (F51.2): consume el digest semanal (`build_weekly_report`) como
única fuente de datos — cartera (estrés F50), Tribunal 7d y salud de ingesta.
Cero lógica de negocio aquí: todo lo que se muestra ya lo calculan los services.

ponytail: cada carga ejecuta el pipeline completo (scorecard full-scan +
fair_value por posición, cache 24h compartida). Con <1k outcomes es instantáneo;
si la portada pesa, cachear el payload 5-15 min con django cache.
"""

from __future__ import annotations

import json
import logging
import math
from collections import Counter
from datetime import date
from decimal import Decimal
from typing import Any

from django.contrib import admin, messages
from django.db.models import Count, Exists, Max, OuterRef, Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_POST

from apps.core.models import SystemEvent
from apps.core.services.evaluation import EvaluationError, StructuralBlockError, evaluate_now
from apps.core.services.panorama import build_panorama
from apps.filings.models import Company, Filing
from apps.fundamentals.services.trends import quality_trends
from apps.market.models import DailyPrice
from apps.market.services.calendar import upcoming_events
from apps.market.services.radar import sector_rotation, sweep_compare
from apps.portfolio.models import Position
from apps.supply_chain.models import CustomerMention, Extraction, SupplierMention
from apps.whales.models import Filer13FHolding, WatchedFiler

logger = logging.getLogger(__name__)

SPARK_DAYS = 180
CALENDAR_DAYS_AHEAD = 45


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
    """Radar v2 (Fase 61): CAZA sobre anclas sanas certificadas + sweep F52.

    Fuente primaria: anchor_candidates (ValuationFact con guardianes Fase X).
    SweepSurvivor queda como vista secundaria hasta que corra la campaña real
    (backlog §49).
    """
    from apps.market.services.radar import anchor_candidates

    candidates = anchor_candidates(limit=12)
    compare = sweep_compare(days=7, limit=12)
    rotation = sector_rotation(months=6)

    caza_table = {
        "headers": ["Ticker", "Sector", "Precio", "Fair Value", "P/FV", "Margen %", "Ancla"],
        "rows": [
            [
                {
                    "content": c["ticker"],
                    "href": reverse("panorama_company", args=[c["ticker"]]),
                    "class": "font-semibold",
                },
                c["sector"],
                f"${c['price']:,.2f}",
                f"${c['fair_value']:,.2f}",
                f"{c['ratio']:.2f}x",
                {
                    "content": f"{c['upside_pct']:+.1f}%",
                    "class": "text-[#39FF14]" if c["upside_pct"] >= 0 else "text-[#FF2B1D]",
                },
                f"{c['period_end']} · {c['model_used']}",
            ]
            for c in candidates
        ],
    }

    sector_totals: dict[str, int] = {}
    for week in rotation["weeks"]:
        for sector, count in week["sectors"].items():
            sector_totals[sector] = sector_totals.get(sector, 0) + count
    max_count = max(sector_totals.values(), default=0)
    sector_hexes = [
        {
            "sector": sector,
            "count": count,
            "pct": round(count / max_count * 100, 1) if max_count else 0.0,
        }
        for sector, count in sorted(sector_totals.items(), key=lambda kv: -kv[1])[:12]
    ]

    compare_table = {
        "headers": ["Ticker", "Sector", "Sweep", "P/E", "EV/EBITDA", "FCF yield", "D/E"],
        "rows": [
            [
                c["ticker"],
                c["sector"],
                c["swept_at"],
                _fmt(c["pe"]),
                _fmt(c["ev_ebitda"]),
                _fmt(c["fcf_yield_pct"], "%"),
                _fmt(c["debt_to_equity"]),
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
            caza_table=caza_table,
            has_caza=bool(candidates),
            caza_state="ok" if candidates else "warn",
            compare_table=compare_table,
            has_compare=bool(compare),
            sweep_state="ok" if compare else "warn",
            sector_hexes=sector_hexes,
            has_rotation=bool(rotation["weeks"]),
            rotation_table=rotation_table,
            rotation_state="ok" if rotation["weeks"] else "warn",
        ),
    )


def calendar_view(request: HttpRequest) -> HttpResponse:
    """Calendario v2 (F61): ex-dividendos proyectados y ventanas de filing.

    El héroe prioriza la ventana ABIERTA (start <= hoy <= end) sobre el
    próximo filing: una ventana en curso es más accionable que una futura.
    Cada evento lleva days_until; los filings marcan posición activa.
    """
    events = upcoming_events(days_ahead=CALENDAR_DAYS_AHEAD)
    today = date.today()
    active_tickers = set(
        Position.objects.filter(status=Position.Status.ACTIVE).values_list(
            "company__ticker", flat=True
        )
    )

    def _as_date(value: Any) -> date:
        return date.fromisoformat(value) if isinstance(value, str) else value

    filings: list[dict[str, Any]] = []
    for f in events["filings"]:
        start = _as_date(f["expected_window_start"])
        end = _as_date(f["expected_window_end"])
        filings.append(
            {
                **f,
                "start": start,
                "end": end,
                "days_until": (start - today).days,
                "in_window": start <= today <= end,
                "has_position": f["ticker"] in active_tickers,
            }
        )

    in_window = [f for f in filings if f["in_window"]]

    def _order_key(f: dict[str, Any]) -> tuple[bool, Any]:
        # Abiertas primero (la que antes cierra), luego por proximidad —
        # el orden del calendario es el orden de accionabilidad.
        return (not f["in_window"], f["end"] if f["in_window"] else f["days_until"])

    filings.sort(key=_order_key)
    next_filing = None
    if in_window:
        # la que antes cierra — el reloj que corre más rápido
        first = min(in_window, key=lambda f: f["end"])
        next_filing = {**first, "days_until": 0}
    else:
        upcoming = [f for f in filings if f["days_until"] >= 0]
        if upcoming:
            next_filing = min(upcoming, key=lambda f: f["days_until"])
    if next_filing is not None:
        next_filing["in_window"] = bool(in_window)

    dividends_table = {
        "headers": ["EN", "Ticker", "Ex-div estimado", "Gap anual", "Último real", "Posición"],
        "rows": [
            [
                f"{(date.fromisoformat(e['estimated_ex_date']) - today).days}d",
                {
                    "content": e["ticker"],
                    "href": reverse("panorama_company", args=[e["ticker"]]),
                    "class": "font-semibold" if e["has_position"] else "",
                },
                e["estimated_ex_date"],
                _fmt(e["median_annual_gap_days"], "d"),
                e["last_actual_ex_date"],
                {"content": "sí", "class": "font-semibold"} if e["has_position"] else "watchlist",
            ]
            for e in events["dividends"]
        ],
    }
    filings_table = {
        "headers": ["EN", "Ticker", "Form", "Ventana estimada", "Último filing"],
        "rows": [
            [
                "ABIERTA" if f["in_window"] else f"{f['days_until']}d",
                {
                    "content": f["ticker"],
                    "href": reverse("panorama_company", args=[f["ticker"]]),
                    "class": "font-semibold" if f["has_position"] else "",
                },
                f["form_type"],
                f"{f['expected_window_start']} → {f['expected_window_end']}",
                _fmt(f["last_filing_date"]),
            ]
            for f in filings
        ],
    }
    div_active = [e for e in events["dividends"] if e.get("has_position")]
    filing_active = [f for f in filings if f["has_position"]]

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
            div_state="ok" if events["dividends"] else "warn",
            filings_table=filings_table,
            has_filings=bool(events["filings"]),
            filing_state=(
                "bad"
                if in_window
                else "warn"
                if next_filing is not None and next_filing["days_until"] <= 7
                else "ok"
                if events["filings"]
                else "warn"
            ),
            has_active=(bool(div_active) or bool(filing_active)),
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


def _panel_state(value: float | None, *, warn_below: float, bad_below: float) -> str:
    """LED de estado: ok/warn/bad con los umbrales de las métricas del grid."""
    if value is None:
        return "ok"
    if value < bad_below:
        return "bad"
    if value < warn_below:
        return "warn"
    return "ok"


def _pl_diverging(stress: dict[str, Any]) -> dict[str, Any]:
    """P/L // LATENTE (Fase 61): datos de barras divergentes desde el cero.

    Escala común -50..+100 (la del gauge), expandida si alguna acción se
    sale. Sin precio → fila con '—', barra vacía (jamás inventado).
    """
    pl_values = [
        p["unrealized_pl_pct"] for p in stress["positions"] if p["unrealized_pl_pct"] is not None
    ]
    vmin = min([-50.0, *pl_values])
    vmax = max([100.0, *pl_values])
    span = vmax - vmin
    zero_pct = -vmin / span * 100

    def bar(pl: float | None) -> dict[str, Any] | None:
        if pl is None:
            return None
        width = abs(pl) / span * 100
        return {
            "left_pct": round(zero_pct if pl >= 0 else zero_pct - width, 2),
            "width_pct": round(width, 2),
            "neg": pl < 0,
        }

    total_pl = stress["totals"]["unrealized_pl_pct"]
    total_usd = stress["totals"]["unrealized_pl_abs"]
    rows = [
        {
            "ticker": p["ticker"],
            "pl_pct": p["unrealized_pl_pct"],
            "pl_usd": p["unrealized_pl_abs"],
            "bar": bar(p["unrealized_pl_pct"]),
        }
        for p in sorted(
            stress["positions"],
            key=lambda r: (r["unrealized_pl_pct"] is None, -(r["unrealized_pl_pct"] or 0)),
        )
    ]
    return {
        "total": {"pl_pct": total_pl, "pl_usd": total_usd, "bar": bar(total_pl)},
        "rows": rows,
        "axis": {"zero_pct": round(zero_pct, 2), "vmin": vmin, "vmax": vmax},
    }


def _oscilloscope(runs_7d: list[dict[str, Any]]) -> dict[str, Any]:
    """OSC-01 (Fase 61): osciloscopio de ingesta con ejes honestos.

    Y = nº de runs por día en ESCALA COMPARTIDA (las tres tracks son
    comparables entre sí, cada una no se normaliza a su propio máximo).
    X = los 7 días reales de la ventana. Texto fuera del SVG
    (preserveAspectRatio=none estira el texto).
    """
    max_v = max((max(r["ok"], r["failed"], r["corrupt"]) for r in runs_7d), default=0)
    if max_v == 0:
        max_v = 1
    mid_v = round(max_v / 2)
    x0, x1, y0, y1 = 0, 800, 4, 116
    n = len(runs_7d)

    def x_at(i: int) -> float:
        return x0 + (x1 - x0) * i / max(n - 1, 1)

    def y_at(v: int) -> float:
        return y1 - (y1 - y0) * (v / max_v)

    parts: list[str] = []
    for v in (0, mid_v, max_v):
        y = y_at(v)
        parts.append(f'<line x1="0" y1="{y:.0f}" x2="800" y2="{y:.0f}" class="osc-grid"/>')
    for i in range(n):
        x = x_at(i)
        parts.append(f'<line x1="{x:.0f}" y1="{y0}" x2="{x:.0f}" y2="{y1}" class="osc-tick"/>')
    for key, cls in (
        ("ok", "osc-line--ok"),
        ("failed", "osc-line--fail"),
        ("corrupt", "osc-line--corrupt"),
    ):
        pts = " ".join(f"{x_at(i):.0f},{y_at(r[key]):.0f}" for i, r in enumerate(runs_7d))
        parts.append(f'<polyline points="{pts}" class="osc-line {cls}"/>')
    last_day = runs_7d[-1]["day"] if runs_7d else ""
    return {
        "svg": mark_safe(
            f'<svg viewBox="0 0 800 120" preserveAspectRatio="none">{"".join(parts)}</svg>'
        ),
        "y_max": max_v,
        "y_mid": mid_v,
        "range_left": runs_7d[0]["day"][5:] if runs_7d else "",
        "range_right": last_day[5:] if runs_7d else "",
        "range_full": f"{runs_7d[0]['day']} → {last_day}" if runs_7d else "",
        "total_runs": sum(r["ok"] + r["failed"] for r in runs_7d),
        "total_corrupt": sum(r["corrupt"] for r in runs_7d),
    }


def dashboard(request: HttpRequest) -> HttpResponse:
    panorama = build_panorama()
    report = panorama["report"]
    stress = report["stress"]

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

    # Espejo Alpaca (A.2+): operaciones del sistema en el dashboard. Best-
    # effort — el broker caído no tumba el PANORAMA (panel "indisponible").
    # Una sola construcción del cliente (L2): espejo + cuenta comparten svc.
    mirror: dict[str, Any] | None = None
    mirror_state = "warn"
    mirror_pl_total: Any = None
    try:
        from decimal import Decimal

        from apps.broker.alpaca_service import AlpacaService
        from apps.broker.services.mirror import run_mirror

        _svc = AlpacaService()
        try:
            try:
                mirror = run_mirror(service=_svc)
                mirror_state = "ok"
                pl_values = [
                    row["unrealized_pl"]
                    for row in [*mirror["positions"], *mirror["unknown"]]
                    if row["unrealized_pl"] is not None
                ]
                if mirror["total"]:
                    mirror_pl_total = sum(pl_values, start=Decimal("0"))
            except Exception:
                logger.exception("espejo Alpaca indisponible para el PANORAMA")
            try:
                account = _svc.get_account()
            except Exception:
                logger.exception("cuenta Alpaca indisponible para el PANORAMA")
        finally:
            _svc.close()

    except Exception:
        logger.exception("cliente Alpaca indisponible para el PANORAMA")

    # Tesoro Real (B.1): equity/cash/buying_power en la meta del espejo.
    # Bloque independiente: la ceguera del bróker no colapsa el panel.
    account: dict[str, Any] | None = None
    try:
        from apps.broker.alpaca_service import AlpacaService

        account = AlpacaService().get_account()
    except Exception:
        logger.exception("cuenta Alpaca indisponible para el PANORAMA")

    # Paneles del espejo (distribución + P/L latente del broker): mismo
    # vocabulario visual que los manuales, datos de Alpaca, read-only.
    mirror_dist: list[dict[str, Any]] | None = None
    mirror_pl_panel: dict[str, Any] | None = None
    mv_total: Any = None
    if mirror is not None:
        from decimal import Decimal

        merged = [*mirror["positions"], *mirror["unknown"]]
        mv_total = sum(
            (row["market_value"] for row in merged if row["market_value"]),
            Decimal("0"),
        )
        if mv_total:
            mirror_dist = sorted(
                (
                    {
                        "ticker": row.get("ticker") or row["symbol"],
                        "weight_pct": round(float(row["market_value"] / mv_total * 100), 2),
                    }
                    for row in merged
                    if row["market_value"]
                ),
                key=lambda r: -r["weight_pct"],
            )
            cost_total = sum(
                (row["cost_basis"] for row in merged if row["cost_basis"]),
                Decimal("0"),
            )
            pl_abs_total = mirror_pl_total or Decimal("0")
            shim = {
                "positions": [
                    {
                        "ticker": row.get("ticker") or row["symbol"],
                        "unrealized_pl_pct": (
                            float(row["unrealized_plpc"])
                            if row["unrealized_plpc"] is not None
                            else None
                        ),
                        "unrealized_pl_abs": row["unrealized_pl"],
                    }
                    for row in merged
                ],
                "totals": {
                    "unrealized_pl_pct": (
                        float(pl_abs_total / cost_total * 100) if cost_total else None
                    ),
                    "unrealized_pl_abs": pl_abs_total,
                },
            }
            mirror_pl_panel = _pl_diverging(shim)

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

    # La barra de estado es una alarma real: nombra la causa (conteo por tag
    # de las anomalías ya computadas) y enlaza al panel de detalle.
    tag_counts = Counter(a["tag"] for a in anomalies)
    state_reasons = " · ".join(f"{n}x{t}" for t, n in tag_counts.most_common(4))

    # Barra de rango del P/L: misma escala -50..+100 del gauge SVG.
    pl_bar_pct = None
    if pl_pct is not None:
        pl_bar_pct = round(min(max((pl_pct + 50) / 150, 0.0), 1.0) * 100, 1)

    # P/L // LATENTE (Fase 61): barras divergentes desde el eje cero.
    # Escala fija -50..+100 (la del gauge), expandida si una acción se sale.
    pl_panel = _pl_diverging(stress)
    pl_zero_pct = (
        -pl_panel["axis"]["vmin"] / (pl_panel["axis"]["vmax"] - pl_panel["axis"]["vmin"]) * 100
    )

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
            portfolio_table=_portfolio_table(stress),
            totals=totals,
            has_positions=bool(stress["positions"]),
            positions=stress["positions"],
            pl_bar_pct=pl_bar_pct,
            pl_zero_pct=round(pl_zero_pct, 2),
            pl_panel=pl_panel,
            anomalies=anomalies,
            funnel=funnel,
            verdicts=verdicts,
            outcomes=outcomes,
            events=panorama["events"],
            anchors=panorama["anchors"],
            calendar=panorama["calendar"],
            joyas=report["joyas"],
            runs_osc=_oscilloscope(panorama["runs_7d"]),
            blocks=panorama["blocks"],
            osc_state=_panel_state(funnel["ok_pct"], warn_below=90, bad_below=70),
            blocks_state=(
                "ok"
                if panorama["blocks"]["total"] < 50
                else "warn"
                if panorama["blocks"]["total"] <= 100
                else "bad"
            ),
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
            state_reasons=state_reasons,
            magi_sources=magi_sources,
            has_magi=bool(magi_sources),
            mirror=mirror,
            mirror_state=mirror_state,
            mirror_pl_total=mirror_pl_total,
            account=account,
            mirror_dist=mirror_dist,
            mirror_mv_total=mv_total if mirror_dist else None,
            mirror_pl_panel=mirror_pl_panel,
        ),
    )


GAUGE_COLORS = {
    "cyan": "#00FFFF",
    "green": "#00FF00",
    "orange": "#FF9900",
    "red": "#FF0000",
    "magenta": "#FF00FF",
}

# Código de señal unificado (5 niveles) — leyenda compartida en los templates.
SIGNAL_COLORS = {
    "muy_neg": "#FF3030",  # rojo brillante
    "neg": "#FF9900",
    "neu": "#D8D8D0",
    "pos": "#50FF50",
    "muy_pos": "#39FF14",  # verde brillante
}


def _tier_color(value: float, tiers: list[tuple[float, str]]) -> str:
    """Color de señal: primer (límite, nivel) cuyo límite >= valor."""
    for limit, level in tiers:
        if value <= limit:
            return SIGNAL_COLORS.get(level, SIGNAL_COLORS["neu"])
    return SIGNAL_COLORS.get(tiers[-1][1], SIGNAL_COLORS["neu"])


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
    tiers: list[tuple[float, str]] | None = None,
    size: int = 160,
    show_ticks: bool = True,
    wobble: bool = False,
) -> str:
    """Gauge de aguja server-side — puerto del Gauge needle de nerv-ui.

    Arco 220° (start 160°), 13 ticks, aguja, caja de valor. None → "" (el
    template decide con sus flags has_*).

    Color binario legacy: threshold + below_is_bad → rojo al cruzar. Nuevo:
    `tiers=[(límite, nivel), ...]` ascendente por valor → color de señal
    continuo (SIGNAL_COLORS) en aguja, arco y caja; threshold se ignora.

    `wobble=True` activa la deriva de volocímetro vía nerv_waveform.js:
    el JS posiciona la aguja desde data-value/data-vmin/data-vmax y le
    aplica una oscilación suave alrededor del ángulo base.
    """
    if value is None:
        return ""
    span = max(1.0, vmax - vmin)
    pct = max(0.0, min(1.0, (value - vmin) / span))
    if tiers:
        stroke = _tier_color(value, tiers)
    else:
        breach = threshold is not None and (
            value < threshold if below_is_bad else value > threshold
        )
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
    if threshold is not None and not tiers:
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


def _diverging_bar_svg(
    value: float | None,
    *,
    label: str = "",
    unit: str = "%",
    vmin: float = -50,
    vmax: float = 150,
    tiers: list[tuple[float, str]] | None = None,
    size: int = 160,
) -> str:
    """Barra divergente horizontal — para señales con rango asimétrico
    (upside: -100..∞ no cabe en un arco). Eje cero al centro, relleno
    desde el centro hasta el valor con color de señal, flecha si el
    valor se sale de escala, caja de valor exacto como el gauge.
    """
    if value is None:
        return ""
    span = vmax - vmin
    zero_x = 4 + (0 - vmin) / span * 92
    clamped = max(vmin, min(vmax, value))
    value_x = 4 + (clamped - vmin) / span * 92
    stroke = _tier_color(clamped, tiers) if tiers else SIGNAL_COLORS["neu"]
    parts = [
        f'<div class="nerv-gauge" style="width:{size}px">',
        f'<svg viewBox="0 0 100 78" width="{size}" height="{round(size * 0.78)}" '
        'role="img" aria-label="barra divergente" class="nerv-gauge__svg">',
        '<rect x="10" y="8" width="80" height="60" fill="none" '
        'stroke="rgba(224,224,224,0.08)" stroke-width="1"/>',
        # pista + eje cero
        '<rect x="4" y="32" width="92" height="12" fill="rgba(224,224,224,0.06)" '
        'stroke="rgba(224,224,224,0.15)" stroke-width="0.6"/>',
        f'<line x1="{zero_x:.1f}" y1="28" x2="{zero_x:.1f}" y2="48" '
        'stroke="rgba(224,224,224,0.45)" stroke-width="1"/>',
        # relleno desde el cero hasta el valor
        f'<rect x="{min(zero_x, value_x):.1f}" y="33" '
        f'width="{abs(value_x - zero_x):.1f}" height="10" fill="{stroke}" fill-opacity="0.85"/>',
    ]
    if value > vmax:
        parts.append(f'<polygon points="96,38 90,34 90,42" fill="{stroke}"/>')
    elif value < vmin:
        parts.append(f'<polygon points="4,38 10,34 10,42" fill="{stroke}"/>')
    parts += [
        f'<text x="4" y="56" fill="rgba(224,224,224,0.42)" font-size="5" '
        f'font-family="monospace">{round(vmin)}{unit}</text>',
        f'<text x="96" y="56" text-anchor="end" fill="rgba(224,224,224,0.42)" '
        f'font-size="5" font-family="monospace">+{round(vmax)}{unit}</text>',
        '<rect x="22" y="57" width="56" height="16" fill="black" '
        f'stroke="{stroke}" stroke-width="1"/>'
        f'<text x="50" y="68.5" text-anchor="middle" fill="{stroke}" font-size="11" '
        'letter-spacing="0.8" font-family="monospace" font-weight="bold">'
        f"{value:+.0f}{unit}</text>",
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
        # clamp: valores negativos → altura 0 (rect inválido en SVG si es negativo)
        h = max(0.0, round((v / vmax) * chart_h, 1))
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


def _price_chart_svg(rows: list[dict[str, Any]], anchor: float | None) -> str:
    """Gráfico de precio v2: línea cyan NERV + área, min/max etiquetados,
    fechas de extremos, último cierre marcado, ancla punteada naranja y
    minipanel de volumen debajo con escala propia.

    `rows` = [{"d": date, "c": close, "v": volume}, ...] de más antiguo a
    más reciente. El ancla entra en la escala (lo/hi), así siempre visible.
    """
    pts = [r for r in rows if r["c"] is not None]
    if len(pts) < 2:
        return ""
    chart_w, price_h, vol_h, pad_t, gap, axis_h = 800, 130, 36, 12, 8, 12
    total_h = pad_t + price_h + gap + vol_h + axis_h
    closes = [r["c"] for r in pts]
    values = closes + ([anchor] if anchor is not None else [])
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    price_base = pad_t + price_h
    vol_top = price_base + gap
    n = len(pts)

    def py(c: float) -> float:
        return round(price_base - (c - lo) / span * price_h, 1)

    def px(i: int) -> float:
        return round(i / (n - 1) * chart_w, 1)

    line = " ".join(f"{px(i)},{py(c)}" for i, c in enumerate(closes))
    parts = [
        f'<svg viewBox="0 0 {chart_w} {total_h}" class="w-full h-auto" '
        'role="img" aria-label="grafico de precio vs ancla">',
        f'<rect x="0.5" y="0.5" width="{chart_w - 1}" height="{total_h - 1}" fill="none" '
        'stroke="rgba(224,224,224,0.08)" stroke-width="1"/>',
    ]
    # grid + etiquetas min/mid/max a la derecha
    for value, y in ((hi, py(hi)), ((lo + hi) / 2, py((lo + hi) / 2)), (lo, py(lo))):
        parts.append(
            f'<line x1="0" y1="{y}" x2="{chart_w}" y2="{y}" '
            'stroke="rgba(224,224,224,0.08)" stroke-width="1"/>'
            f'<text x="{chart_w - 4}" y="{round(y - 2, 1)}" text-anchor="end" '
            f'fill="rgba(224,224,224,0.42)" font-size="9" font-family="monospace">'
            f"{value:,.0f}</text>"
        )
    # área + línea de precio
    parts.append(
        f'<polygon points="{line} {chart_w},{price_base} 0,{price_base}" '
        'fill="rgba(0,255,255,0.07)"/>'
    )
    parts.append(f'<polyline fill="none" stroke="#00FFFF" stroke-width="2" points="{line}"/>')
    # ancla punteada etiquetada (izquierda, para no chocar con min/max)
    if anchor is not None:
        ay = py(anchor)
        parts.append(
            f'<line x1="0" y1="{ay}" x2="{chart_w}" y2="{ay}" stroke="#FF9900" '
            'stroke-width="1.5" stroke-dasharray="4 4"/>'
            f'<text x="4" y="{round(ay - 4, 1)}" fill="#FF9900" font-size="10" '
            f'font-family="monospace" font-weight="bold">${anchor:,.0f} · justo</text>'
        )
    # último cierre marcado
    last_y = py(closes[-1])
    parts.append(
        f'<circle cx="{chart_w}" cy="{last_y}" r="3.5" fill="#00FFFF" '
        'stroke="#000" stroke-width="1"/>'
        f'<text x="{chart_w - 4}" y="{round(last_y + 11, 1)}" text-anchor="end" fill="#00FFFF" '
        f'font-size="10" font-family="monospace" font-weight="bold">${closes[-1]:,.0f}</text>'
    )
    # fechas de extremos
    parts.append(
        f'<text x="0" y="{total_h - 2}" fill="rgba(224,224,224,0.42)" font-size="9" '
        f'font-family="monospace">{pts[0]["d"].isoformat()}</text>'
    )
    parts.append(
        f'<text x="{chart_w}" y="{total_h - 2}" text-anchor="end" fill="rgba(224,224,224,0.42)" '
        f'font-size="9" font-family="monospace">{pts[-1]["d"].isoformat()}</text>'
    )
    # minipanel de volumen (escala propia)
    vols = [r["v"] or 0.0 for r in pts]
    vmax = max(vols) or 1.0
    slot = chart_w / n
    for i, v in enumerate(vols):
        h = v / vmax * vol_h
        if h <= 0:
            continue
        parts.append(
            f'<rect x="{round(i * slot + 1, 1)}" y="{round(vol_top + vol_h - h, 1)}" '
            f'width="{round(max(1.0, slot - 2), 1)}" height="{round(h, 1)}" '
            'fill="rgba(224,224,224,0.28)"/>'
        )
    parts.append(
        f'<line x1="0" y1="{vol_top + vol_h}" x2="{chart_w}" y2="{vol_top + vol_h}" '
        'stroke="rgba(224,224,224,0.15)" stroke-width="1"/>'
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
    """Panorama de una empresa: brief F46 por secciones + chart precio/ancla/volumen."""
    from apps.core.services.brief import company_brief

    symbol = ticker.strip().upper()
    company = get_object_or_404(Company, ticker=symbol)
    brief = company_brief(symbol)
    price_rows = [
        {"d": row["trade_date"], "c": row["close"], "v": row["volume"]}
        for row in DailyPrice.objects.filter(company=company, close__isnull=False)
        .order_by("-trade_date")
        .values("trade_date", "close", "volume")[:SPARK_DAYS]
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

    ratios = brief.get("ratios") or {}
    dividends = brief.get("dividends") or {}
    roe = ratios.get("return_on_equity")
    payout = dividends.get("payout_ratio")
    outcome_stats = brief.get("outcome_stats") or {}
    # el brief pone una 'note' genérica cuando no hay scoring: la retiramos
    # para que el template distinga N/A banco de faltan statements.
    scoring = dict(brief.get("scoring") or {})
    scoring.pop("note", None)

    def _pct(value: float | None) -> float | None:
        return value * 100 if value is not None else None

    return render(
        request,
        "admin/company_detail.html",
        _ctx(
            request,
            title=f"{symbol} — {company.name or 'empresa'}",
            ticker=symbol,
            company=company,
            verdict=verdict,
            scoring_pairs=_kv_pairs(scoring),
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
            price_chart=_price_chart_svg(price_rows, fair_value.get("fair_price")),
            chart_days=SPARK_DAYS,
            has_chart=len(price_rows) >= 2,
            trends_table=_trends_table(trends),
            has_trends=bool(trends),
            piotroski_gauge=gauge_svg(
                latest.get("piotroski_f_score"),
                label="PIOTROSKI F",
                unit="",
                vmin=0,
                vmax=9,
                tiers=[(1, "muy_neg"), (3, "neg"), (5, "neu"), (7, "pos"), (9, "muy_pos")],
                size=132,
            ),
            altman_gauge=gauge_svg(
                latest.get("altman_z_score"),
                label="ALTMAN Z",
                unit="",
                vmin=0,
                vmax=8,
                tiers=[(1.1, "muy_neg"), (1.81, "neg"), (3, "neu"), (5, "pos"), (8, "muy_pos")],
                size=132,
            ),
            upside_bar=_diverging_bar_svg(
                fair_value.get("upside_pct"),
                label="UPSIDE VS ANCLA",
                vmin=-50,
                vmax=150,
                tiers=[(-30, "muy_neg"), (-10, "neg"), (10, "neu"), (25, "pos"), (150, "muy_pos")],
                size=132,
            ),
            roe_gauge=gauge_svg(
                _pct(roe),
                label="ROE",
                unit="%",
                vmin=0,
                vmax=30,
                tiers=[(5, "muy_neg"), (10, "neg"), (15, "neu"), (20, "pos"), (30, "muy_pos")],
                size=132,
            ),
            payout_gauge=gauge_svg(
                _pct(payout),
                label="PAYOUT",
                unit="%",
                vmin=0,
                vmax=100,
                tiers=[(25, "muy_pos"), (40, "pos"), (60, "neu"), (80, "neg"), (100, "muy_neg")],
                size=132,
            ),
            age_gauge=gauge_svg(
                proposal.get("verdict_age_days"),
                label="VEREDICTO · EDAD",
                unit="d",
                vmin=0,
                vmax=60,
                tiers=[(7, "muy_pos"), (14, "pos"), (30, "neu"), (45, "neg"), (60, "muy_neg")],
                size=132,
            ),
            hitrate_gauge=gauge_svg(
                outcome_stats.get("hit_rate_pct"),
                label="HIT RATE NIVEL",
                unit="%",
                vmin=0,
                vmax=100,
                tiers=[(30, "muy_neg"), (45, "neg"), (55, "neu"), (70, "pos"), (100, "muy_pos")],
                size=132,
            ),
            is_bank=(company.sic or "").startswith("60"),
            news=brief.get("news") or [],
            scoring=scoring,
            ui_state=ui_state,
            magi_notes=magi_notes,
            quant_context=[c for c in brief.get("quant_context", []) if c],
            rationale_max_chars=300,
        ),
    )


MONITOR_WINDOWS = (
    ("semana", 7),
    ("mes", 31),
    ("trimestre", 92),
    ("semestre", 183),
    ("año", 365),
)


def _monitor_payload() -> dict[str, Any]:
    """F6.B: salud de ingesta por empresa — todo BD local, cero red.

    Ventanas acumulativas (una empresa con precios de ayer cuenta en todas
    las ventanas hasta su antigüedad). Severidad: BLOCKED > CRITICAL
    (sin precios o sin balance) > STALE (>trimestre) > NOSTMT > OK.
    """
    from datetime import timedelta

    from apps.filings.models import Company, IngestionBlock
    from apps.market.models import DailyPrice
    from apps.nlp.models import CompanySentiment

    today = date.today()
    sentiment_for = CompanySentiment.objects.filter(company=OuterRef("pk"))
    rows = list(
        Company.objects.annotate(
            last_price=Max("daily_prices__trade_date"),
            last_balance=Max(
                "statements__period_end",
                filter=Q(statements__statement_type="balance"),
            ),
            has_sentiment=Exists(sentiment_for),
        ).values(
            "ticker",
            "name",
            "sector",
            "exchange",
            "last_price",
            "last_balance",
            "has_sentiment",
        )
    )
    blocks = {b["ticker"]: b["reason"] for b in IngestionBlock.objects.values("ticker", "reason")}

    def age_days(d):
        return (today - d).days if d else None

    alerts = []
    windows_prices = {name: 0 for name, _ in MONITOR_WINDOWS}
    windows_stmts = {name: 0 for name, _ in MONITOR_WINDOWS}
    gaps = {"no_prices": 0, "no_balance": 0, "no_sentiment": 0}
    table_rows = []
    n_ok = 0

    for r in rows:
        ticker = r["ticker"]
        p_age = age_days(r["last_price"])
        b_age = age_days(r["last_balance"])
        if not r["has_sentiment"]:
            gaps["no_sentiment"] += 1
        if p_age is None:
            gaps["no_prices"] += 1
        if b_age is None:
            gaps["no_balance"] += 1

        for name, days in MONITOR_WINDOWS:
            if p_age is not None and p_age <= days:
                windows_prices[name] += 1
            if b_age is not None and b_age <= days:
                windows_stmts[name] += 1

        blocked_reason = blocks.get(ticker)
        if blocked_reason:
            state = "BLOCKED"
        elif p_age is None or p_age > MONITOR_WINDOWS[4][1]:
            state = "CRITICAL"
        elif p_age > MONITOR_WINDOWS[2][1]:
            state = "STALE"
        elif b_age is None:
            state = "NOSTMT"
        else:
            state = "OK"
            n_ok += 1

        entry = {
            "ticker": ticker,
            "company_name": r["name"] or ticker,
            "state": state,
            "severity": {"BLOCKED": 0, "CRITICAL": 1, "STALE": 2, "NOSTMT": 3}.get(state, 4),
            "reason": f"bloqueo estructural: {blocked_reason}" if blocked_reason else "",
            "sector": r["sector"] or "—",
            "exchange": r["exchange"] or "—",
            "last_price": r["last_price"].isoformat() if r["last_price"] else "—",
            "price_age": str(p_age) if p_age is not None else "—",
            "last_balance": r["last_balance"].isoformat() if r["last_balance"] else "—",
        }
        alerts.append(entry)
        if state != "OK":
            table_rows.append(entry)

    alerts.sort(key=lambda e: e["severity"])
    return {
        "kpis": {
            "total": len(rows),
            "ok": n_ok,
            "stale": sum(1 for a in alerts if a["state"] == "STALE"),
            "nostmt": sum(1 for a in alerts if a["state"] == "NOSTMT"),
            "critical": sum(1 for a in alerts if a["state"] == "CRITICAL"),
            "blocked": sum(1 for a in alerts if a["state"] == "BLOCKED"),
        },
        "alerts": alerts,
        "table_rows": table_rows,
        "windows": [
            {"label": label, "prices": windows_prices[label], "stmts": windows_stmts[label]}
            for label, _ in MONITOR_WINDOWS
        ],
        "gaps": gaps,
        "ingestion_week": {
            "filings": Filing.objects.filter(
                created_at__gte=timezone.now() - timedelta(days=7)
            ).count(),
            "prices": DailyPrice.objects.filter(trade_date__gte=today - timedelta(days=7)).count(),
        },
    }


def monitor_view(request: HttpRequest) -> HttpResponse:
    """F6.B v2: salud operativa — universo activo protagonista, telemetría
    de corridas (ingestion_telemetry) y alertas completas con cap."""
    from apps.core.services.ingestion_telemetry import build_report
    from apps.core.services.universe import active_universe

    payload = _monitor_payload()
    telemetry = build_report()
    universe = active_universe()
    universe_set = set(universe["tickers"])

    alerts = payload["alerts"]
    for entry in alerts:
        entry["in_universe"] = entry["ticker"] in universe_set
    # el universo activo manda: sus alertas primero, luego severidad
    alerts.sort(key=lambda e: (not e["in_universe"], e["severity"]))
    table_rows = [e for e in alerts if e["state"] != "OK"]
    cap = 80

    failed_7d = telemetry["last_7d"]["failed_runs"]
    runs_state = "bad" if failed_7d else ("warn" if telemetry["last_24h"]["runs"] == 0 else "ok")

    context: dict[str, Any] = {
        "title": "MONITOR",
        **payload,
        "alerts": alerts,
        "table_rows": table_rows,
        "table_shown": table_rows[:cap],
        "hidden_count": max(0, len(table_rows) - cap),
        "universe": universe,
        "telemetry": telemetry,
        "runs_state": runs_state,
    }
    return render(request, "admin/monitor.html", _ctx(request, **context))


def performance_view(request: HttpRequest) -> HttpResponse:
    """F6.A: rendimiento histórico del Tribunal — scorecard por fuente,
    nivel y modelo + próximas maduraciones. Solo lectura de BD local."""
    from apps.supply_chain.models import ThesisTransition, VerdictOutcome
    from apps.supply_chain.services.outcomes import (
        DEFAULT_HORIZON_MONTHS,
        add_months,
        build_scorecard,
    )

    card = build_scorecard()
    pending_qs = (
        VerdictOutcome.objects.filter(status=VerdictOutcome.Status.PENDING)
        .select_related("verdict__company")
        .order_by("verdict__created_at")
    )
    pending_n = pending_qs.count()
    matured_n = VerdictOutcome.objects.filter(status=VerdictOutcome.Status.MATURED).count()
    unmeasurable_n = VerdictOutcome.objects.filter(
        status=VerdictOutcome.Status.UNMEASURABLE
    ).count()

    pend_rows = [
        {
            "ticker": o.verdict.company.ticker,
            "verdict": o.verdict.verdict,
            "base": (o.verdict.created_at.date().isoformat()),  # fecha de la deliberación
            "due": add_months(
                timezone.localtime(o.verdict.created_at).date(),
                DEFAULT_HORIZON_MONTHS,
            ).isoformat(),
        }
        for o in pending_qs[:12]
    ]
    next_due = min((r["due"] for r in pend_rows), default=None)

    level_order = ["STRONG_BUY", "BUY", "SPECULATIVE_BUY", "WEAK_SELL", "SELL", "TOXIC"]
    by_level = card.get("by_verdict_level", {})
    present = [lv for lv in level_order if by_level.get(lv, {}).get("hit_rate_pct") is not None]
    levels_svg = ""
    if present:
        levels_svg = bars_svg(
            [by_level[lv]["hit_rate_pct"] or 0 for lv in present],
            labels=[lv[:6] for lv in present],
            width=360,
            height=110,
        )

    oracle_sources = [
        {
            "name": src,
            "n": d["n"],
            "hits": d["hits"],
            "hit_rate": d["hit_rate_pct"],
            "alpha": d["median_alpha_pct"],
            "led": "green"
            if (d["hit_rate_pct"] or 0) >= 50
            else "red"
            if d["hit_rate_pct"] is not None
            else "gray",
            "status": "HIT"
            if (d["hit_rate_pct"] or 0) >= 50
            else "MISS"
            if d["hit_rate_pct"] is not None
            else "—",
        }
        for src, d in (card.get("by_source") or {}).items()
        if d.get("n")
    ]
    oracle_sources.sort(key=lambda x: -int(x["n"] or 0))

    by_model_rows = [
        {"name": mdl, "n": d["n"], "hit_rate": d["hit_rate_pct"], "alpha": d["median_alpha_pct"]}
        for mdl, d in (card.get("by_model") or {}).items()
        if d.get("n")
    ]

    # Capa causal (F57): estados de tesis, últimas transiciones y propuestas 💡
    from apps.core.models import SystemEvent

    thesis_counts = {
        row["thesis_state"]: row["n"]
        for row in VerdictOutcome.objects.values("thesis_state").annotate(n=Count("id"))
    }
    recent_transitions = [
        {
            "date": t.created_at.date().isoformat(),
            "ticker": t.outcome.verdict.company.ticker,
            "from": t.from_state,
            "to": t.to_state,
            "reason": t.reason,
        }
        for t in ThesisTransition.objects.select_related("outcome__verdict__company").order_by(
            "-created_at"
        )[:10]
    ]
    proposal_qs = SystemEvent.objects.filter(kind=SystemEvent.Kind.PROPOSAL).order_by("-created_at")
    proposal_n = proposal_qs.count()
    proposals = [
        {"date": e.created_at.date().isoformat(), "text": e.message} for e in proposal_qs[:5]
    ]

    context: dict[str, Any] = {
        "title": "RENDIMIENTO",
        "horizon_months": DEFAULT_HORIZON_MONTHS,
        "global_card": card,
        "empty": matured_n == 0,
        "matured_n": matured_n,
        "pending_n": pending_n,
        "unmeasurable_n": unmeasurable_n,
        "next_due": next_due,
        "oracle_sources": oracle_sources,
        "levels_svg": levels_svg,
        "thesis_counts": thesis_counts,
        "recent_transitions": recent_transitions,
        "proposals": proposals,
        "proposal_n": proposal_n,
        "by_level_rows": [
            {
                "level": lv,
                "n": by_level[lv]["n"],
                "hits": by_level[lv]["hits"],
                "hit_rate": by_level[lv]["hit_rate_pct"],
                "alpha": by_level[lv]["median_alpha_pct"],
            }
            for lv in present
        ],
        "by_model_rows": by_model_rows,
        "pend_rows": pend_rows,
    }
    return render(request, "admin/performance.html", _ctx(request, **context))


def _short_name(name: str) -> str:
    """Nombre + un apellido (F61): 'April McClain Delaney' → 'April McClain D.'.

    Dos tokens → intactos. Inicial media ya compacta ('David J. Taylor') →
    intacta. Tres+ tokens → segundo token completo + inicial del último.
    """
    parts = (name or "").strip().split()
    if len(parts) <= 2 or (len(parts) == 3 and parts[1].endswith(".")):
        return name
    return f"{parts[0]} {parts[1]} {parts[-1][0]}."


def _age_cell(age_days: int) -> dict[str, str]:
    """Frescura de la deliberación (F61): ≤7d fresca, 8-14d envejeciendo,
    >14d caducada para decisiones — el outcome formal madura a 6 meses, pero
    como señal de trading un análisis de >2 semanas habla de otro mercado."""
    cls = "age-ok" if age_days <= 7 else "age-warn" if age_days <= 14 else "age-stale"
    en = "hoy" if age_days == 0 else f"{age_days}d"
    return {"content": en, "class": f"age {cls}"}


def _recent_verdicts_table(
    limit: int = 20, sort: str = "fecha", direction: str = "desc"
) -> dict[str, Any]:
    """Memoria v2 (F61): tabla NERV con edad, desenlace y orden por columna.

    Duplicados fuera: solo el ÚLTIMO veredicto de cada ticker (la memoria
    completa está en el admin de TribunalVerdict). Sorting server-side con
    toggle asc/desc por columna (?sort=<key>&dir=asc|desc).
    """
    from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
    from apps.supply_chain.services.outcomes import is_hit

    rows = TribunalVerdict.objects.select_related("company").order_by("-created_at")
    seen_tickers: set[str] = set()
    selected: list[tuple[Any, int]] = []
    for v in rows:
        ticker = v.company.ticker
        if ticker in seen_tickers:
            continue
        seen_tickers.add(ticker)
        age_days = (timezone.localdate() - timezone.localtime(v.created_at).date()).days
        selected.append((v, age_days))
        if len(selected) >= limit:
            break
    outcome_map: dict[Any, VerdictOutcome] = {}
    for o in VerdictOutcome.objects.filter(verdict__in=[v.pk for v, _ in selected]):
        outcome_map[o.verdict.pk] = o
    items: list[tuple[Any, VerdictOutcome | None, int]] = [
        (v, outcome_map.get(v.pk), age) for v, age in selected
    ]

    def _outcome_rank(v: Any, o: VerdictOutcome | None) -> tuple[int, float]:
        # Orden de OUTCOME asc: best first — HIT, MISS, PENDING, UNMEAS/—.
        if o is None or o.status == VerdictOutcome.Status.UNMEASURABLE:
            return (3, 0.0)
        if o.status == VerdictOutcome.Status.PENDING:
            return (2, 0.0)
        alpha = float(o.alpha_pct) if o.alpha_pct is not None else 0.0
        return (0 if is_hit(v.verdict, alpha) else 1, -alpha)

    sorters = {
        "en": lambda item: item[2],
        "ticker": lambda item: item[0].company.ticker,
        "empresa": lambda item: (item[0].company.name or "").lower(),
        "veredicto": lambda item: item[0].verdict,
        "outcome": lambda item: _outcome_rank(item[0], item[1]),
        "fuente": lambda item: item[0].source,
        "fecha": lambda item: item[0].created_at,
    }
    items.sort(key=sorters.get(sort, sorters["fecha"]), reverse=direction == "desc")

    headers: list[dict[str, str]] = []
    for key, label in (
        ("en", "EN"),
        ("ticker", "Ticker"),
        ("empresa", "Empresa"),
        ("veredicto", "Veredicto"),
        ("outcome", "OUTCOME"),
        ("fuente", "Fuente"),
        ("fecha", "Fecha"),
    ):
        active = key == sort
        next_dir = "desc" if (active and direction == "asc") else "asc"
        arrow = " ▲" if active and direction == "asc" else " ▼" if active else ""
        headers.append(
            {
                "label": f"{label}{arrow}",
                "url": f"?sort={key}&dir={next_dir}",
                "active": "1" if active else "",
            }
        )

    body: list[list[dict[str, str] | str]] = []
    for v, outcome, age_days in items:
        en_cell = _age_cell(age_days)
        panorama_url = reverse("panorama_company", args=[v.company.ticker])
        company_name = v.company.name or "—"
        ticker_link = format_html(
            '<a href="{}" style="color: var(--nerv-cyan);'
            " text-decoration: underline;"
            ' text-underline-offset: 3px;">{}</a>',
            panorama_url,
            v.company.ticker,
        )
        verdict_cell = {
            "content": v.verdict,
            "class": "trib-sbuy"
            if v.verdict == "STRONG_BUY"
            else "trib-buy"
            if v.verdict == "BUY"
            else "trib-cond"
            if v.verdict == "SPECULATIVE_BUY"
            else "trib-wsell"
            if v.verdict == "WEAK_SELL"
            else "trib-sell"
            if v.verdict == "SELL"
            else "trib-toxic"
            if v.verdict == "TOXIC"
            else "dim",
        }
        if outcome is None:
            outcome_cell: dict[str, str] | str = {"content": "—", "class": "dim"}
        elif outcome.status == VerdictOutcome.Status.PENDING:
            outcome_cell = {"content": "PENDING", "class": "trib-pending"}
        elif outcome.status == VerdictOutcome.Status.UNMEASURABLE:
            outcome_cell = {"content": "UNMEAS", "class": "dim"}
        elif outcome.alpha_pct is None:
            outcome_cell = {"content": "MATURED", "class": "dim"}
        else:
            alpha = float(outcome.alpha_pct)
            hit = is_hit(v.verdict, alpha)
            outcome_cell = {
                "content": f"{'HIT' if hit else 'MISS'} {alpha:+.1f}%",
                "class": "trib-hit" if hit else "trib-miss",
            }
        body.append(
            [
                en_cell,
                ticker_link,
                {"content": company_name, "class": "text-white"},
                verdict_cell,
                outcome_cell,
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
    session_ts = str(row.pk)[:8]
    return {
        "ticker": row.company.ticker,
        "company_name": row.company.name or row.company.ticker,
        "sector": row.company.sector or "",
        "sic": row.company.sic or "",
        "exchange": row.company.exchange or "",
        "verdict": row.verdict,
        "rationale": row.rationale,
        "conclusion": "\n".join(conclusion_lines),
        "model": row.model or "—",
        "estimated_cost": float(row.estimated_cost) if row.estimated_cost is not None else None,
        "verdict_pk": str(row.pk),
        "session_id": session_ts,
        "duration_ms": row.duration_ms,
        "modules": [
            {"codename": codename, "role": role, "lines": module_reports[role]}
            for codename, role in MAGI_REPLAY_ROLES
        ],
    }


def evaluate_view(request: HttpRequest) -> HttpResponse:
    """Vista MAGI (F53.A): lanza el Tribunal síncronamente y reproduce la
    deliberación con replay typewriter. `?verdict=<pk>` re-muestra una
    ejecución histórica en modo REPLAY (estático desde TribunalVerdict).

    Doctrina Fase F (F-3): la única vista mutante del admin NO usa
    transaction.atomic() a nivel macro — las llamadas a red/LLM no deben
    retener locks en la DB (una deliberación dura minutos). La atomicidad se
    relega a los servicios subordinados: la ingesta persiste por ítem
    (resumible ante crash) y record_verdict es atómico. El double-submit del
    formulario dispararía dos deliberaciones: se tolera como historia
    append-only del Tribunal (coste 2x, sin corrupción).
    """

    sort_param = request.GET.get("sort") or "fecha"
    dir_param = request.GET.get("dir")
    context: dict[str, Any] = {
        "title": "Evaluar",
        "result": None,
        "replay": False,
        "error_line": None,
        "recent_table": _recent_verdicts_table(
            sort=sort_param,
            direction=dir_param if dir_param in ("asc", "desc") else "desc",
        ),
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
        try:
            context["result"] = evaluate_now(ticker)
        except StructuralBlockError as exc:
            context["error_line"] = f"ERR // DEFECTO ESTRUCTURAL — {exc}"
        except EvaluationError as exc:
            context["error_line"] = f"ERR // {exc}"
        except Exception:
            logger.exception("evaluate view falló para %r", ticker)
            context["error_line"] = "ERR // FALLO INESPERADO DEL SISTEMA — revisa logs del servidor"
        if context["result"]:
            result = context["result"]
            # F5.AC: sesión = UUID corto persistido (pk del veredicto)
            result["session_id"] = result.get("verdict_pk", "")[:8]

    # F5.G: tema visual MAGI (data-verdict → kanji colectivo)
    if context["result"]:
        verdict_text = str(context["result"].get("verdict", ""))
        if "SELL" in verdict_text or "TOXIC" in verdict_text:
            context["verdict_theme"], context["verdict_kanji"] = "sell", "拒絶"
        elif "SPECULATIVE_BUY" in verdict_text:
            context["verdict_theme"], context["verdict_kanji"] = "cond", "状態"
        else:
            context["verdict_theme"], context["verdict_kanji"] = "buy", "合意"
        # F61: sello por NIVEL — tintado para todos, brillo solo para los
        # radicales (S.BUY y TOXIC son los extremos de convicción).
        context["stamp_class"] = {
            "STRONG_BUY": "is-sbuy",
            "BUY": "is-buy",
            "SPECULATIVE_BUY": "is-cond",
            "WEAK_SELL": "is-wsell",
            "SELL": "is-sell",
            "TOXIC": "is-toxic",
        }.get(verdict_text, "is-buy")

    return render(request, "admin/evaluate.html", _ctx(request, **context))


def _shared_counterparties(kind: str) -> list[dict[str, Any]]:
    """F6.C: proveedores (kind="supplier") o clientes (kind="customer") compartidos.

    Diferencia de lectura: un PROVEEDOR compartido es riesgo de insumos
    (aguas arriba — si falla, varias empresas se quedan sin material);
    un CLIENTE compartido es concentración de demanda (aguas abajo —
    si recorta pedidos, golpea a varias a la vez). La mecánica de
    agregación es idéntica: agrupar menciones por nombre normalizado.
    """
    cartera = set(
        Position.objects.filter(status=Position.Status.ACTIVE).values_list(
            "company__ticker", flat=True
        )
    )
    model = SupplierMention if kind == "supplier" else CustomerMention
    mentions = model.objects.select_related("extraction", "extraction__company")
    # ponytail: severidad = nº de dependientes únicos. La variante "risk high
    # en filing" descartada: 27/27 extractions la tienen hoy (ruido universal).
    stop = ("unnamed", "multiple sources", "various", "single or limited", "single source")
    registry: dict[str, dict[str, Any]] = {}
    for m in mentions:
        ticker = m.extraction.company.ticker
        key = m.name.casefold().strip()
        if key.startswith(stop):
            continue
        entry = registry.setdefault(key, {"display": m.name, "companies": [], "in_cartera": 0})
        if ticker not in entry["companies"]:
            entry["companies"].append(ticker)
        if ticker in cartera:
            entry["in_cartera"] += 1
    rows = []
    for entry in registry.values():
        n = len(entry["companies"])
        entry["n"] = n
        entry["in_cartera"] = min(entry["in_cartera"], n)
        entry["severity"] = "high" if n >= 3 else ("medium" if n == 2 else "low")
        rows.append(entry)
    rows.sort(key=lambda r: (-r["n"], r["display"]))
    return rows


def supply_chain_view(request: HttpRequest) -> HttpResponse:
    """F6.C — riesgo sistémico cruzado: contrapartes compartidas entre empresas.

    v2: cobertura honesta (universo activo con análisis vs pendientes),
    riesgos extraídos con superficie y filtro de sistémicas.
    """
    from apps.core.services.universe import active_universe
    from apps.supply_chain.models import RiskMention

    supplier_rows = _shared_counterparties("supplier")
    customer_rows = _shared_counterparties("customer")
    rows = supplier_rows + customer_rows
    for row in rows:
        row["kind"] = "supplier" if row in supplier_rows else "customer"
    supplier_set = {r["display"].casefold() for r in supplier_rows}
    customer_set = {r["display"].casefold() for r in customer_rows}
    shared_both = len(supplier_set & customer_set)
    n_systemic = sum(1 for r in rows if r["n"] >= 2)
    in_cartera = sum(1 for r in rows if r["in_cartera"] > 0)

    universe = active_universe()
    universe_tickers = set(universe["tickers"])
    analyzed = set(Extraction.objects.values_list("company__ticker", flat=True).distinct())
    coverage_n = len(universe_tickers & analyzed)
    coverage_total = len(universe_tickers)
    coverage_pct = round(coverage_n / coverage_total * 100) if coverage_total else 0
    pending_analysis = sorted(universe_tickers - analyzed)

    top_risks = [
        {
            "ticker": r.extraction.company.ticker,
            "category": r.category,
            "severity": r.severity or "medium",
            "summary": r.summary,
        }
        for r in RiskMention.objects.filter(severity="high")
        .select_related("extraction__company")
        .order_by("-created_at")[:15]
    ]
    risk_totals = {
        row["category"]: row["n"]
        for row in RiskMention.objects.values("category").annotate(n=Count("id"))
    }

    context: dict[str, Any] = {
        "title": "SUPPLY CHAIN",
        "rows": rows,
        "n_suppliers": len(supplier_rows),
        "n_customers": len(customer_rows),
        "n_shared_suppliers": sum(1 for r in supplier_rows if r["n"] >= 2),
        "n_shared_customers": sum(1 for r in customer_rows if r["n"] >= 2),
        "shared_both": shared_both,
        "n_systemic": n_systemic,
        "in_cartera": in_cartera,
        "company_count": Company.objects.count(),
        "analyzed_count": len(analyzed),
        "coverage_n": coverage_n,
        "coverage_total": coverage_total,
        "pending_analysis": pending_analysis,
        "coverage_pct": coverage_pct,
        "top_risks": top_risks,
        "risk_totals": risk_totals,
    }
    return render(request, "admin/supply_chain.html", _ctx(request, **context))


def _parse_amount_low(amount_range: str) -> int:
    """Cota inferior de un tramo STOCK Act ('$1,001 - $15,000' → 1001)."""
    import re

    numbers = re.findall(r"[\d,]+", amount_range or "")
    if not numbers:
        return 0
    return int(numbers[0].replace(",", ""))


def _parse_amount_mid(amount_range: str) -> int:
    """Punto medio de un tramo STOCK Act — estimación estándar (F61).

    '$1,001 - $15,000' → 8000. Un solo número → ese número. Sin números → 0.
    """
    import re

    numbers = [int(n.replace(",", "")) for n in re.findall(r"[\d,]+", amount_range or "")]
    if not numbers:
        return 0
    if len(numbers) == 1:
        return numbers[0]
    return (numbers[0] + numbers[1]) // 2


def whales_overview(request: HttpRequest) -> HttpResponse:
    """Panorama de ballenas (F56.e.8): convicción, flujo partidista y feed."""
    from datetime import timedelta

    from apps.whales.models import FilerTransaction
    from apps.whales.services import ingest_13f
    from apps.whales.services.consensus import (
        _insider_signals_batch,
        _politician_signals_batch,
        _superinvestor_signals_batch,
    )

    tickers = sorted(
        set(
            Filer13FHolding.objects.exclude(issuer_ticker="").values_list(
                "issuer_ticker", flat=True
            )
        )
        | set(FilerTransaction.objects.values_list("ticker", flat=True))
    )

    # B1: deltas 13F computados UNA vez por filer (~400 queries) en vez de
    # get_whale_consensus por ticker (~52.000 queries de N+1).
    # Fase A (A-4): insiders y políticos también en batch — una query por
    # fuente para TODO el universo de tickers, no una query por ticker.
    # F61-bis: nombre de empresa junto al ticker en las tarjetas de convicción.
    from apps.filings.models import Company as _Company

    company_names = dict(_Company.objects.filter(ticker__in=tickers).values_list("ticker", "name"))
    since = timezone.now().date() - timedelta(days=90)
    ticker_set = set(tickers)
    supers_batch = _superinvestor_signals_batch(ticker_set)
    insiders_batch = _insider_signals_batch(ticker_set, since)
    politicians_batch = _politician_signals_batch(ticker_set, since)

    consensus_rows: list[dict[str, Any]] = []
    for symbol in tickers:
        insiders = insiders_batch.get(
            symbol, {"count": 0, "total_value_usd": 0.0, "reporters": [], "has_cluster": False}
        )
        supers = supers_batch.get(symbol, {"count": 0, "filers": []})
        politicians = politicians_batch.get(symbol, {"count": 0, "filers": []})
        whale_count = len(insiders["reporters"]) + supers["count"] + politicians["count"]
        if not whale_count:
            continue
        # F61: los políticos compran en TRAMOS legales — se estiman por punto
        # medio (estándar de la casa; el render lo marca ~$ como estimado).
        politician_power = sum(
            _parse_amount_mid(f.get("amount_range", "")) for f in politicians["filers"]
        )
        total_power = round(
            insiders["total_value_usd"] + sum(f["value_usd"] for f in supers["filers"]),
            2,
        )
        consensus_rows.append(
            {
                "ticker": symbol,
                "company_name": company_names.get(symbol, ""),
                "whale_count": whale_count,
                "total_buying_power": total_power + politician_power,
                "power_estimated": politician_power > 0,
                "has_cluster": insiders["has_cluster"],
                "insiders": insiders,
                "superinvestors": supers,
                "politicians": politicians,
            }
        )
    consensus_rows.sort(key=lambda c: (-c["whale_count"], -c["total_buying_power"]))
    top_conviction = consensus_rows[:15]

    # F56.e.8-bis: enlaces Panorama por ticker (batch, cero N+1) + rosters.
    from apps.filings.models import Company

    ticker_links = set(Company.objects.filter(ticker__in=tickers).values_list("ticker", flat=True))
    roster_politicians = [
        {
            "pk": p.pk,
            "party": p.party,
            "chamber": p.chamber,
            "state": p.state,
            "name": p.name,
            "short": _short_name(p.name),
            "notes": p.notes,
            "tx_count": p.tx_count,  # ty: ignore[unresolved-attribute]
        }
        for p in WatchedFiler.objects.filter(kind=WatchedFiler.KIND_POLITICIAN, active=True)
        .annotate(tx_count=Count("transactions"))
        .order_by("-tx_count", "name")
    ]
    roster_superinvestors = [
        {
            "pk": s.pk,
            "name": s.name,
            "holding_count": s.holding_count,  # ty: ignore[unresolved-attribute]
        }
        for s in WatchedFiler.objects.filter(kind=WatchedFiler.KIND_SUPERINVESTOR, active=True)
        .annotate(holding_count=Count("holdings_13f"))
        .order_by("-holding_count", "name")
    ]

    since = timezone.now().date() - timedelta(days=90)
    flows = FilerTransaction.objects.filter(tx_date__gte=since).select_related("filer")
    party_flow: dict[str, dict[str, Any]] = {}
    for row in flows:
        # F61: sin partido → S/P (sin partido), nunca "?" gigante sin explicar.
        party = row.filer.party or "S/P"
        bucket = party_flow.setdefault(party, {"buys": 0, "sells": 0, "tickers": set()})
        if row.side == "BUY":
            bucket["buys"] += 1
        else:
            bucket["sells"] += 1
        bucket["tickers"].add(row.ticker)

    relevant: list[dict[str, str]] = []
    for row in flows.order_by("-tx_date"):
        if row.side == "BUY" and _parse_amount_low(row.amount_range) >= 100_000:
            relevant.append(
                {
                    "date": row.tx_date.isoformat(),
                    "filer": row.filer.name,
                    "party": row.filer.party or "S/P",
                    "ticker": row.ticker,
                    "side": row.side,
                    "amount": row.amount_range,
                    "source": "STOCK Act",
                }
            )
    # B2: la spec incluía 13F — nuevas posiciones (NEW) del último trimestre
    # de mayor valor, con ticker resuelto.
    for filer in WatchedFiler.objects.filter(kind="superinvestor", active=True):
        d_list = ingest_13f.quarters_delta(filer)  # vía módulo: testeable con patch
        for d in d_list:
            if d["action"] != "NEW":
                continue
            holding = Filer13FHolding.objects.filter(
                filer=filer, quarter=d["quarter"], issuer_name=d["issuer_name"]
            ).first()
            if holding is None or not holding.issuer_ticker:
                continue
            relevant.append(
                {
                    # Feed unificado: el trimestre 13F se etiqueta por fuente —
                    # jamás una fecha ISO y un "2026Q3" en la misma columna.
                    "date": f"13F · {holding.quarter}",
                    "filer": filer.name,
                    "party": "13F",
                    "ticker": holding.issuer_ticker,
                    "side": "NEW",
                    "amount": f"${holding.value_usd:,.0f}",
                    "source": "13F-HR",
                }
            )
    relevant.sort(key=lambda r: r["date"], reverse=True)
    relevant = relevant[:10]

    # Fase 1: radar de políticos enfocados — los últimos trades del tier
    # focus con días desde el filing (frescura de la señal privilegiada).
    focus_rows = [
        {
            "filer": row.filer.name,
            "party": row.filer.party or "S/P",
            "state": row.filer.state,
            "ticker": row.ticker,
            "side": row.side,
            "amount": row.amount_range,
            "tx_date": row.tx_date.isoformat(),
            "filing_date": row.filing_date.isoformat(),
            "days_stale": (timezone.now().date() - row.filing_date).days,
        }
        for row in FilerTransaction.objects.filter(filer__focus=True, filer__active=True)
        .select_related("filer")
        .order_by("-filing_date")[:20]
    ]

    return render(
        request,
        "admin/whales_overview.html",
        _ctx(
            request,
            title="Whales 鯨",
            top_conviction=top_conviction,
            ticker_links=ticker_links,
            roster_politicians=roster_politicians,
            roster_superinvestors=roster_superinvestors,
            party_flow=[
                {"party": p, **v, "tickers": len(v["tickers"])}
                for p, v in sorted(party_flow.items())
            ],
            relevant=relevant,
            focus_rows=focus_rows,
        ),
    )


# --- Dossier táctico (Fase T): pólizas Risk-First visibles para el operador --


def _fmt_money(value: Any) -> str:
    return "—" if value is None else f"${float(value):,.2f}"


def _fmt_money_human(value: Any) -> str:
    """Dinero grande legible: $-47.2B, $1.3T, $14.5M — flotantes XBRL crudos no."""
    if value is None:
        return "—"
    n = float(value)
    sign = "-" if n < 0 else ""
    n = abs(n)
    if n >= 1e12:
        return f"{sign}${n / 1e12:.2f}T"
    if n >= 1e9:
        return f"{sign}${n / 1e9:.2f}B"
    if n >= 1e6:
        return f"{sign}${n / 1e6:.2f}M"
    return f"{sign}${n:,.2f}"


def polizas_view(request: HttpRequest) -> HttpResponse:
    """Índice de pólizas tácticas: el libro de órdenes del sistema.

    v2: KPIs conciliados (equity/calor/vivas/techo) + auditoría de ABORTS —
    por qué el libro está vacío cuando la protección del capital abortó.
    """

    from apps.core.models import SystemEvent
    from apps.market.models import DailyPrice
    from apps.tactics.models import TradeBlueprint
    from apps.tactics.services.blueprint import equity_base, heat_used
    from apps.tactics.services.sizing import PORTFOLIO_HEAT_MAX_PCT

    blueprints = TradeBlueprint.objects.select_related("outcome__verdict__company").order_by(
        "-created_at"
    )[:200]
    # un solo query para el último cierre de cada ticker (DISTINCT ON Postgres):
    # la property market_price del modelo queda para acceso one-off (CLI/dossier)
    tickers = list({bp.outcome.verdict.company.ticker for bp in blueprints})
    closes: dict[str, Any] = {}
    if tickers:
        latest_rows = (
            DailyPrice.objects.filter(company__ticker__in=tickers, close__isnull=False)
            .order_by("company__ticker", "-trade_date")
            .distinct("company__ticker")
        )
        closes = {row.company.ticker: row.close for row in latest_rows}

    rows = []
    for bp in blueprints:
        company = bp.outcome.verdict.company
        close = closes.get(company.ticker)
        gap = None
        if close is not None and close > 0:
            price = Decimal(str(close))
            entry = bp.limit_price if bp.status == TradeBlueprint.Status.RESTING else bp.entry_price
            gap = ((entry - price) / price * 100).quantize(Decimal("0.1"))
        rows.append(
            {
                "ticker": company.ticker,
                "company_name": company.name,
                "verdict": bp.outcome.verdict.verdict,
                "status": bp.status,
                "is_resting": bp.status == TradeBlueprint.Status.RESTING,
                "order_status": bp.order_status or "—",
                "market_price": close,
                "gap_pct": gap,
                "entry_price": bp.entry_price,
                "sl_price": bp.sl_price,
                "tp_price": bp.tp_price,
                "capital_at_risk": bp.capital_at_risk,
                "is_stale": bp.status == TradeBlueprint.Status.STALE,
                "url": reverse("tactica_company", args=[company.ticker]),
            }
        )
    resting_n = TradeBlueprint.objects.filter(status=TradeBlueprint.Status.RESTING).count()
    vivas_n = (
        TradeBlueprint.objects.filter(status=TradeBlueprint.Status.GENERATED)
        .exclude(
            order_status__in=[
                TradeBlueprint.OrderStatus.CANCELLED,
                TradeBlueprint.OrderStatus.REJECTED,
            ]
        )
        .count()
    )
    abort_qs = SystemEvent.objects.filter(
        kind=SystemEvent.Kind.TACTICS, dedup_key__contains=":ABORT:"
    ).order_by("-created_at")
    abort_n = abort_qs.count()
    abort_events = [
        {
            "date": e.created_at.date().isoformat(),
            "ticker": e.company.ticker if e.company else "—",
            "reason": e.message,
        }
        for e in abort_qs[:10]
    ]

    equity, equity_source = equity_base()
    heat = heat_used()
    heat_pct = float(heat) / float(equity) * 100 if equity > 0 else 0.0
    return render(
        request,
        "admin/polizas.html",
        _ctx(
            request,
            title="Pólizas 戦術",
            polizas=rows,
            heat=heat,
            equity=equity,
            equity_source=equity_source,
            heat_max=PORTFOLIO_HEAT_MAX_PCT,
            heat_pct=round(heat_pct, 2),
            heat_over=heat_pct > float(PORTFOLIO_HEAT_MAX_PCT),
            vivas_n=vivas_n,
            resting_n=resting_n,
            abort_events=abort_events,
            abort_n=abort_n,
        ),
    )


def tactica_view(request: HttpRequest, ticker: str) -> HttpResponse:
    """Dossier táctico completo de un ticker: póliza, propuesta, ancla, calor y
    eventos. El porqué de NO comprar es contenido de primera clase (jamás silencio).
    """
    from apps.fundamentals.services.intrinsic import intrinsic_anchor
    from apps.market.services.prices import latest_price
    from apps.portfolio.services.proposal import position_proposal
    from apps.supply_chain.models import VerdictOutcome
    from apps.supply_chain.services.verdict_store import latest_verdict
    from apps.tactics.models import TradeBlueprint
    from apps.tactics.services.blueprint import equity_base, heat_used, last_abort_reason
    from apps.tactics.services.sizing import PORTFOLIO_HEAT_MAX_PCT

    symbol = ticker.strip().upper()
    company = get_object_or_404(Company, ticker=symbol)
    outcome = (
        VerdictOutcome.objects.filter(verdict__company=company)
        .select_related("verdict")
        .order_by("-created_at")
        .first()
    )
    bp = (
        TradeBlueprint.objects.filter(outcome__verdict__company=company)
        .select_related("outcome__verdict")
        .order_by("-created_at")
        .first()
    )
    anchor = intrinsic_anchor(company)
    row = latest_price(symbol)
    close = float(row.close) if row is not None and row.close else None
    fair = float(anchor.fair_value) if anchor is not None and anchor.fair_value else None
    upside = (fair - close) / close * 100 if fair is not None and close else None

    try:
        proposal = position_proposal(symbol)
    except ValueError:
        proposal = None

    abort_reason = None if bp is not None else last_abort_reason(symbol)

    banner = None
    if bp is None and abort_reason:
        banner = {"kind": "error", "text": abort_reason}
    elif bp is None and outcome is None:
        banner = {"kind": "error", "text": f"{symbol}: sin veredicto de compra vigente."}
    elif bp is None and fair is not None and close is not None and fair < close:
        banner = {
            "kind": "warning",
            "text": (
                f"PRECIO SOBRE EL ANCLA — fair value ${fair:,.2f} < cierre ${close:,.2f} "
                f"(upside {upside:+.1f}%). Sin margen de seguridad no hay póliza: "
                "empresa correcta, precio incorrecto."
            ),
        }
    elif bp is not None and bp.status == TradeBlueprint.Status.STALE:
        banner = {
            "kind": "warning",
            "text": "Póliza STALE — la tesis dejó de estar vigente; no operar.",
        }

    events = list(
        SystemEvent.objects.filter(kind=SystemEvent.Kind.TACTICS, company=company)
        .order_by("-created_at")[:8]
        .values("created_at", "message")
    )

    anchor_human = (
        {
            field: _fmt_money_human(getattr(anchor, field))
            for field in ("fcf", "net_debt", "dcf_value", "graham_value")
        }
        if anchor is not None
        else {}
    )

    equity, equity_source = equity_base()
    heat = heat_used()
    heat_pct = float(heat) / float(equity) * 100 if equity > 0 else 0.0

    oco_spec = None
    if bp is not None:
        oco_spec = json.dumps(bp.oco_spec, indent=2)

    return render(
        request,
        "admin/tactica.html",
        _ctx(
            request,
            title=f"Táctica {symbol}",
            ticker=symbol,
            company=company,
            verdict=bp.outcome.verdict
            if bp is not None
            else (outcome.verdict if outcome else latest_verdict(symbol)),
            thesis_state=outcome.thesis_state if outcome else "—",
            bp=bp,
            bp_stale=bp is not None and bp.status == TradeBlueprint.Status.STALE,
            oco_spec=oco_spec,
            proposal=proposal,
            anchor=anchor,
            anchor_fair=fair,
            anchor_close=close,
            anchor_upside=upside,
            banner=banner,
            abort_reason=abort_reason,
            events=events,
            equity=equity,
            equity_source=equity_source,
            heat=heat,
            heat_pct=round(heat_pct, 2),
            heat_max=PORTFOLIO_HEAT_MAX_PCT,
            heat_over=heat_pct > float(PORTFOLIO_HEAT_MAX_PCT),
            fmt_money=_fmt_money,
            anchor_human=anchor_human,
        ),
    )


@require_POST  # ty: ignore[invalid-argument-type]
def tactica_recalc(request: HttpRequest, ticker: str) -> HttpResponse:
    """Recalcula FORZADO el ancla del ticker y vuelve al dossier."""
    from apps.fundamentals.services.intrinsic import recalc_anchor

    symbol = ticker.strip().upper()
    try:
        fact = recalc_anchor(symbol)
    except ValueError as exc:
        messages.error(request, f"ERR // {exc}")
    else:
        if fact is None or not fact.fair_value:
            messages.error(
                request, f"ERR // recálculo falló para {symbol}: sin estados suficientes"
            )
        else:
            messages.success(
                request,
                f"ANCLA RECALCULADA // {symbol}: fair value ${fact.fair_value} ({fact.model_used})",
            )
    return redirect("tactica_company", ticker=symbol)


@require_POST  # ty: ignore[invalid-argument-type]
def tactica_generate(request: HttpRequest, ticker: str) -> HttpResponse:
    """Genera (o devuelve) la póliza del ticker y vuelve al dossier."""
    from apps.tactics.services import blueprint as bp_svc

    symbol = ticker.strip().upper()
    try:
        bp = bp_svc.ensure_blueprint(symbol)
    except bp_svc.BlueprintError as exc:
        messages.error(request, f"ERR // {exc}")
    else:
        if bp is None:
            reason = bp_svc.last_abort_reason(symbol) or "generación abortada"
            messages.error(request, f"ERR // {reason}")
        else:
            messages.success(
                request,
                f"PÓLIZA GENERADA // {symbol}: SL {bp.sl_price} · TP {bp.tp_price}",
            )
    return redirect("tactica_company", ticker=symbol)


def diagnostico_overview(request: HttpRequest) -> HttpResponse:
    """Diagnóstico del sistema (auditoría 2026-10-19): hit-rate fast-track
    del Tribunal + autopsia de cierres. Feedback en semanas, no en meses."""
    from apps.supply_chain.services.outcomes import build_scorecard
    from apps.tactics.services.autopsy import autopsy_rows_for_admin

    card = build_scorecard()
    fast = card.get("fast", {})
    from apps.market.services.kronos import kronos_accuracy_report

    kronos_acc = kronos_accuracy_report()
    from apps.tactics.services.execution_metrics import build_report

    execution = build_report(90)
    context = {
        "fast": fast,
        "fast_by_verdict": fast.get("by_verdict_level", {}),
        "fast_by_source": fast.get("by_source", {}),
        "canonical": {k: card.get(k) for k in ("n", "hits", "hit_rate_pct", "median_alpha_pct")},
        "autopsies": autopsy_rows_for_admin(),
        "kronos": kronos_acc.get("by_horizon", {}),
        "kronos_n": kronos_acc.get("n_forecasts", 0),
        "execution": execution,
    }
    return render(request, "admin/diagnostico.html", _ctx(request, **context))
