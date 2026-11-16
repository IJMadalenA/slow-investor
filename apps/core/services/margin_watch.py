"""Vigilante de margen (Fase 49): alertas cuando el precio cruza el ancla.

Watchlist = unión de tres fuentes de verdad (dedupe por ticker):
    1. watchlist.json manual del monitor
    2. posiciones ACTIVE de la cartera
    3. último veredicto en BUY_LEVELS con ≤90 días (convicción no caducada)

Umbrales deterministas sobre fair_value.upside_pct:
    cheap    → upside ≥ CHEAP_UPSIDE_PCT (oportunidad para abrir/adicionar)
    overpaid → upside ≤ OVERPAID_UPSIDE_PCT Y posición activa (aviso poseedor)

Anti-spam semanal: unique (company, kind, week_start anclado a lunes) —
re-cruzar el mismo umbral en la misma semana no re-alerta. Sin datos
(precio/ancla ausentes) → skip contado, jamás falso positivo.
"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from django.utils import timezone

from apps.core.models import MarginAlert
from apps.filings.services.insider import LOOKBACK_DAYS as CONVICTION_DAYS

logger = logging.getLogger(__name__)

WATCHLIST_PATH = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "watchlist.json"
CHEAP_UPSIDE_PCT = 25.0
OVERPAID_UPSIDE_PCT = -10.0


def build_watchlist() -> set[str]:
    """Unión deduplicada de las 3 fuentes. Nunca lanza por archivo ausente."""
    from apps.portfolio.models import Position
    from apps.supply_chain.services.tribunal import BUY_LEVELS

    watched: set[str] = set()

    try:
        data = json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
        watched |= {str(t).upper() for t in data.get("tickers", [])}
    except (OSError, ValueError):
        logger.warning("watchlist.json inaccesible: solo fuentes dinámicas", exc_info=True)

    watched |= set(
        Position.objects.filter(status=Position.Status.ACTIVE).values_list(
            "company__ticker", flat=True
        )
    )

    since = timezone.now() - timedelta(days=CONVICTION_DAYS)
    for verdict in latest_verdicts_since(since):
        if verdict["verdict"] in BUY_LEVELS:
            watched.add(verdict["ticker"])
    return watched


def latest_verdicts_since(since: Any) -> list[dict[str, str]]:
    """ÚLTIMO veredicto por empresa desde una fecha: [{ticker, verdict}].

    Last-wins por empresa: un BUY antiguo no mete a la watchlist a una
    empresa cuya sentencia más reciente fue SELL.
    """
    from apps.supply_chain.models import TribunalVerdict

    latest: dict[int, dict[str, str]] = {}
    for row in (
        TribunalVerdict.objects.filter(created_at__gte=since)
        .exclude(source__startswith="experiment:")
        .order_by("created_at")
        .values("company_id", "company__ticker", "verdict")
    ):
        latest[row["company_id"]] = {
            "ticker": row["company__ticker"],
            "verdict": row["verdict"],
        }
    return list(latest.values())


def _week_start(today: date) -> date:
    """Lunes de la semana actual (ancla del anti-spam, coherente con F47)."""
    return today - timedelta(days=today.weekday())


def check_margins() -> dict[str, Any]:
    """Recorre la watchlist, cruza umbrales y persiste/alerta las novedades."""
    from apps.filings.models import Company
    from apps.market.services.fair_value import fair_value
    from apps.portfolio.models import Position

    watchlist = sorted(build_watchlist())
    today = timezone.now().date()
    week = _week_start(today)
    active_tickers = set(
        Position.objects.filter(status=Position.Status.ACTIVE).values_list(
            "company__ticker", flat=True
        )
    )

    alerts: list[dict[str, Any]] = []
    evaluated = skipped_no_data = 0
    for symbol in watchlist:
        company = Company.objects.filter(ticker=symbol).first()
        if company is None:
            skipped_no_data += 1
            continue
        fv = fair_value(symbol)
        upside = fv.get("upside_pct")
        price = fv.get("price")
        if upside is None or price is None or fv.get("fair_price") is None:
            skipped_no_data += 1
            continue
        evaluated += 1

        kind: str | None = None
        if upside >= CHEAP_UPSIDE_PCT:
            kind = MarginAlert.Kind.CHEAP
        elif upside <= OVERPAID_UPSIDE_PCT and symbol in active_tickers:
            kind = MarginAlert.Kind.OVERPAID
        if kind is None:
            continue

        _, created_flag = MarginAlert.objects.update_or_create(
            company=company,
            kind=kind,
            week_start=week,
            defaults={"upside_pct": float(upside)},
        )
        if created_flag:
            alerts.append(
                {
                    "ticker": symbol,
                    "kind": kind,
                    "upside_pct": round(float(upside), 2),
                    "price": price,
                    "fair_price": fv.get("fair_price"),
                    "has_position": symbol in active_tickers,
                }
            )
    return {
        "watched": len(watchlist),
        "evaluated": evaluated,
        "skipped_no_data": skipped_no_data,
        "alerts": alerts,
    }


def format_margin_text(payload: dict[str, Any]) -> str:
    """Mensaje batch único. Sin alertas → cadena vacía (silencio total)."""
    alerts = payload["alerts"]
    if not alerts:
        return ""
    lines = [f"🔎 VIGILANTE DE MARGEN — {len(alerts)} alerta(s)"]
    for alert in alerts:
        emoji = "💎" if alert["kind"] == "cheap" else "⚠️"
        tag = "posición activa" if alert["has_position"] else "sin posición"
        lines.append(
            f"{emoji} {alert['ticker']} [{alert['kind']}] upside "
            f"{alert['upside_pct']:+.1f}% · precio {alert['price']} vs justo "
            f"{alert['fair_price']} · {tag}"
        )
    lines.append(f"Vigilados: {payload['watched']} · sin datos: {payload['skipped_no_data']}")
    return "\n".join(lines)


def run_margin_watch() -> dict[str, Any]:
    """Vía única CLI/endpoint/n8n: vigilar y alertar. Silencioso si nada cruza."""
    from apps.core.services.alerts import send_telegram_alert

    payload = check_margins()
    message = format_margin_text(payload)
    alerted = bool(message) and send_telegram_alert(message)
    return {"payload": payload, "message": message, "alerted": alerted}
