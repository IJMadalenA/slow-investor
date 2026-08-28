"""Alertas diarias proactivas (F54): ex-dividendos de posiciones activas,
ventanas de resultados próximas y veredictos BUY caducados sin refresh.

Vía única compartida por CLI y endpoint n8n (patrón F43/F47): el workflow 08
dispara el endpoint; CLI/curl reusan la misma función. Sin contenido relevante
no hay mensaje (silencio = todo bajo control); sin token Telegram el envío es
silencioso (dev).

ponytail: umbral stale fijo (30d) — si algún día depende del horizonte de
tesis, moverlo a settings.
"""

from __future__ import annotations

import logging
from typing import Any

from django.utils import timezone

from apps.core.services import alerts
from apps.market.services.calendar import upcoming_events
from apps.supply_chain.services.tribunal import stale_buys

logger = logging.getLogger("apps")

ALERT_DAYS_AHEAD = 7
STALE_BUY_DAYS = 30
CAP_LINES = 10  # cap por sección en Telegram (patrón F43)


def build_daily_alerts(
    days_ahead: int = ALERT_DAYS_AHEAD, stale_days: int = STALE_BUY_DAYS
) -> dict[str, Any]:
    """Cuatro secciones, todas sobre datos ya en BD (cero LLM, cero red externa)."""
    events = upcoming_events(days_ahead=days_ahead)
    whales = _whale_alert_lines()
    return {
        "days_ahead": days_ahead,
        # solo posiciones ACTIVAS: el ex-div de una watchlist no es actionable
        "dividends": [d for d in events["dividends"] if d.get("has_position")],
        "filings": list(events["filings"]),
        "stale_buys": stale_buys(stale_days),
        "whales": whales,
    }


def _whale_alert_lines() -> list[str]:
    """🐋 señal de ballenas sobre cartera U watchlist (F56.d)."""
    from apps.core.services.margin_watch import build_watchlist
    from apps.whales.services.consensus import get_whale_consensus

    lines: list[str] = []
    for symbol in sorted(build_watchlist()):
        consensus = get_whale_consensus(symbol)
        if consensus["whale_count"] == 0:
            continue
        parts: list[str] = []
        if consensus["insiders"]["count"]:
            parts.append(f"insiders {consensus['insiders']['count']}x")
        if consensus["superinvestors"]["count"]:
            parts.append(f"superinvestors {consensus['superinvestors']['count']}x")
        if consensus["politicians"]["count"]:
            parts.append(f"políticos {consensus['politicians']['count']}x")
        cluster = " · CLUSTER" if consensus["has_cluster"] else ""
        lines.append(f"🐋 {symbol}: {' + '.join(parts)}{cluster}")
    return lines


def _capped(items: list[Any]) -> tuple[list[Any], int]:
    """Recorte por sección → (visibles, nº ocultos)."""
    extra = max(0, len(items) - CAP_LINES)
    return items[:CAP_LINES], extra


def daily_alerts_text(payload: dict[str, Any]) -> str:
    """Formato Telegram; vacío si no hay nada que alertar."""
    today = timezone.localtime().date()
    lines: list[str] = [f"⏰ ALERTAS DIARIAS · {today.isoformat()}"]
    dividends, extra_div = _capped(payload["dividends"])
    for d in dividends:
        gap = d.get("median_annual_gap_days")
        gap_txt = f" · gap medio {gap}d" if gap else ""
        lines.append(f"📅 EX-DIV · {d['ticker']} · est. {d['estimated_ex_date']}{gap_txt}")
    if extra_div:
        lines.append(f"…+{extra_div} más ex-div")
    filings, extra_fil = _capped(payload["filings"])
    for f in filings:
        lines.append(
            f"📊 RESULTADOS · {f['ticker']} {f['form_type']} · "
            f"ventana {f['expected_window_start']} → {f['expected_window_end']}"
        )
    if extra_fil:
        lines.append(f"…+{extra_fil} más resultados")
    stale, extra_stale = _capped(payload["stale_buys"])
    for s in stale:
        lines.append(
            f"♻️ RE-EVALUAR · {s['ticker']} · {s['verdict']} hace {s['age_days']}d sin refresh"
        )
    if extra_stale:
        lines.append(f"…+{extra_stale} más re-evaluaciones")
    whales, extra_whales = _capped(payload["whales"])
    for w in whales:
        lines.append(w)
    if extra_whales:
        lines.append(f"…+{extra_whales} más señales de ballenas")

    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def run_daily_alerts(
    days_ahead: int = ALERT_DAYS_AHEAD, stale_days: int = STALE_BUY_DAYS
) -> dict[str, Any]:
    """Vía única: build → formato → Telegram. Devuelve el detalle completo."""
    payload = build_daily_alerts(days_ahead=days_ahead, stale_days=stale_days)
    message = daily_alerts_text(payload)
    alerted = bool(message) and alerts.send_telegram_alert(message)
    return {
        "dividends": payload["dividends"],
        "filings": payload["filings"],
        "stale_buys": payload["stale_buys"],
        "message": message,
        "alerted": alerted,
    }
