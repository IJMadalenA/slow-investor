"""Propuesta de posición (Fase 40): sizing determinista, cero LLM.

Matemática pura sobre datos locales (veredicto + precios + posiciones).
Solo advisory: nunca escribe Position — la cartera sigue siendo humana vía admin.
"""

from __future__ import annotations

from typing import Any

from django.utils import timezone

from apps.fundamentals.services.scoring import (
    altman_zone,
    calculate_altman_z_score,
    scoring_snapshot,
)
from apps.market.services import fair_value
from apps.market.services.prices import latest_price
from apps.portfolio.models import Position
from apps.supply_chain.services.outcomes import build_scorecard
from apps.supply_chain.services.tribunal import BUY_LEVELS
from apps.supply_chain.services.verdict_store import latest_verdict

# ponytail: caps fijos aprobados en diseño; si algún día dependen del perfil
# de riesgo del inversor, moverlos a settings.
WEIGHT_CAPS_PCT = {"STRONG_BUY": 5.0, "BUY": 3.0, "SPECULATIVE_BUY": 1.5}
ADD_FRACTION = 0.5  # tramo ADD: mitad del cap del nivel
# Cap agregado por empresa (auditoría 2026-09-09): la suma de todos los
# compromisos vivos con UNA tesis (llenado + reposo pendiente) jamás supera
# cap nivel x este múltiplo. 1.5 = un solo ADD legal, el doble-bajo muerto.
ADD_AGGREGATE_MULT = 1.5


def level_cap_pct(verdict, company) -> tuple[float, list[str]]:
    """Cap de peso por nivel de veredicto + guard Altman distress.

    DRY Fase 58: única fuente de la ley de cap, compartida con el motor
    táctico (apps.tactics). Devuelve (cap_pct, warnings).
    """
    warnings: list[str] = []
    cap = WEIGHT_CAPS_PCT.get(verdict.verdict, 0.0)
    if verdict.verdict not in BUY_LEVELS:
        return 0.0, warnings
    snapshot = scoring_snapshot(company)
    if snapshot is None:
        warnings.append("scoring indisponible (faltan statements)")
    else:
        z = calculate_altman_z_score(snapshot.current, snapshot.market_cap)
        zone = altman_zone(z) if z is not None else None
        if zone == "distress":
            cap /= 2
            warnings.append("Altman distress: cap reducido a la mitad")
    return cap, warnings


def _last_close(ticker: str) -> float | None:
    row = latest_price(ticker)
    if row is None or row.close is None or row.close <= 0:
        return None
    return float(row.close)


def position_proposal(ticker: str) -> dict[str, Any]:
    """Propuesta de sizing para un ticker según el último veredicto del Tribunal."""
    symbol = ticker.strip().upper()
    verdict = latest_verdict(symbol)
    if verdict is None:
        raise ValueError(f"sin veredictos registrados para {symbol}")

    age_days = (timezone.now().date() - verdict.created_at.date()).days
    warnings: list[str] = []
    cap, cap_warnings = level_cap_pct(verdict, verdict.company)
    warnings.extend(cap_warnings)

    portfolio_value = 0.0
    ticker_value = 0.0
    has_position = False
    for p in Position.objects.filter(status=Position.Status.ACTIVE).select_related("company"):
        close = _last_close(p.company.ticker) or float(p.average_buy_price)
        value = float(p.shares) * close
        portfolio_value += value
        if p.company.ticker == symbol:
            has_position = True
            ticker_value = value

    current_weight_pct = ticker_value / portfolio_value * 100 if portfolio_value > 0 else 0.0

    if verdict.verdict not in BUY_LEVELS:
        action = "NONE"
        suggested = 0.0
        remaining = 0.0
    else:
        remaining = round(cap - current_weight_pct, 2)
        if remaining <= 0:
            action = "HOLD_OBSERVE"
            suggested = 0.0
        elif has_position:
            action = "ADD_DCA"
            suggested = min(remaining, cap * ADD_FRACTION)
        else:
            action = "OPEN_NEW"
            suggested = min(cap, max(remaining, 0.0))

    card = build_scorecard().get("by_verdict_level", {}).get(verdict.verdict, {})

    fv = fair_value.fair_value(symbol)
    fair_price = fv.get("fair_price")
    upside = fv.get("upside_pct")
    if action in ("OPEN_NEW", "ADD_DCA") and upside is not None and upside < 0:
        warnings.append(f"comprando sobre fair value (upside {upside:+.1f}%)")
    warnings.extend(fv.get("warnings", []))

    return {
        "ticker": symbol,
        "verdict": verdict.verdict,
        "verdict_source": verdict.source,
        "verdict_age_days": age_days,
        "action": action,
        "current_weight_pct": round(current_weight_pct, 2),
        "max_weight_pct": cap,
        "suggested_weight_pct": round(suggested, 2),
        "headroom_pct": remaining,
        "hit_rate_level": card.get("hit_rate_pct"),
        "level_samples": card.get("n", 0),
        "fair_value_price": fair_price,
        "upside_pct": upside,
        "vs_sector": fv.get("vs_sector", {}),
        "warnings": warnings,
        "rationale": verdict.rationale,
    }
