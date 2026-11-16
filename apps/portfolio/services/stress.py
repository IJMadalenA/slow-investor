"""Estrés de cartera (Fase 50): vista agregada de las posiciones activas.

Composición pura de services existentes — cero modelos nuevos. Los lotes DCA
de un mismo ticker se agregan en una fila (shares sumadas, coste medio
ponderado) y cada posición se audita contra el cap de su nivel de veredicto
(misma regla de proposal, con penalización Altman incluida), la zona Altman
y el ancla de fair value.
"""

from __future__ import annotations

from typing import Any

from django.db.models import QuerySet

from apps.core.services.margin_watch import CHEAP_UPSIDE_PCT
from apps.fundamentals.services.scoring import (
    altman_zone,
    calculate_altman_z_score,
    scoring_snapshot,
)
from apps.market.services.fair_value import fair_value
from apps.portfolio.models import Position
from apps.portfolio.services.proposal import WEIGHT_CAPS_PCT, _last_close
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services.tribunal import BUY_LEVELS


def _group_active_lots() -> dict[str, dict[str, Any]]:
    """Lotes ACTIVE agrupados por ticker: shares y coste acumulados."""
    grouped: dict[str, dict[str, Any]] = {}
    for position in _active_positions():
        ticker = position.company.ticker
        acc = grouped.setdefault(
            ticker,
            {"company": position.company, "lots": 0, "shares": 0.0, "cost": 0.0},
        )
        acc["lots"] += 1
        acc["shares"] += float(position.shares)
        acc["cost"] += float(position.shares) * float(position.average_buy_price)
    return grouped


def _active_positions() -> QuerySet[Position]:
    return Position.objects.filter(status=Position.Status.ACTIVE).select_related("company")


def _cap_for(
    verdict_level: str | None, zone: str | None, warnings: list[str], ticker: str
) -> float | None:
    """Cap del nivel de veredicto; la mitad si la zona Altman es distress."""
    if verdict_level is None:
        return None
    cap = WEIGHT_CAPS_PCT.get(verdict_level)
    if cap is None:
        return None
    if zone == "distress":
        cap /= 2
        warnings.append(f"{ticker}: Altman distress — cap reducido a la mitad")
    return cap


def portfolio_stress() -> dict[str, Any]:
    """Tabla de estrés por ticker + agregados de cartera. Nunca lanza por fila."""
    grouped = _group_active_lots()
    warnings: list[str] = []
    rows: list[dict[str, Any]] = []

    portfolio_value = 0.0
    cost_total = 0.0

    # Primera pasada: valor de mercado por ticker para pesos reales.
    prices: dict[str, float] = {}
    fallback: set[str] = set()
    for ticker, acc in grouped.items():
        close = _last_close(ticker)
        if close is not None:
            prices[ticker] = close
        else:
            # Sin precio: valuar al coste (P/L latente 0, jamás inventado).
            fallback.add(ticker)
            prices[ticker] = acc["cost"] / acc["shares"] if acc["shares"] > 0 else 0.0
        portfolio_value += acc["shares"] * prices[ticker]
        cost_total += acc["cost"]

    breaches: list[dict[str, Any]] = []
    distress_zones: list[str] = []
    cheap_holdings: list[dict[str, Any]] = []
    non_buy_holdings: list[dict[str, str]] = []

    for ticker, acc in sorted(grouped.items()):
        row_warnings: list[str] = []
        shares = acc["shares"]
        cost = acc["cost"]
        price = prices[ticker]
        value = shares * price
        average_buy = cost / shares if shares > 0 else None
        if ticker in fallback:
            row_warnings.append("sin precio de mercado — valuado a coste medio")

        verdict = (
            TribunalVerdict.objects.filter(company=acc["company"])
            .exclude(source__startswith="experiment:")
            .first()
        )
        verdict_level = verdict.verdict if verdict is not None else None
        if verdict is None:
            row_warnings.append("sin veredicto registrado")
        elif verdict_level not in BUY_LEVELS:
            non_buy_holdings.append({"ticker": ticker, "verdict": str(verdict_level)})
            row_warnings.append(f"posición activa con veredicto {verdict_level}")

        z: float | None = None
        zone: str | None = None
        snapshot = scoring_snapshot(acc["company"])
        if snapshot is None:
            row_warnings.append("scoring indisponible (faltan statements)")
        else:
            z = calculate_altman_z_score(snapshot.current, snapshot.market_cap)
            zone = altman_zone(z)
        cap = _cap_for(verdict_level, zone, row_warnings, ticker)

        weight = round(value / portfolio_value * 100, 2) if portfolio_value > 0 else 0.0
        headroom = round(cap - weight, 2) if cap is not None else None
        if cap is not None and weight > cap:
            breaches.append({"ticker": ticker, "weight_pct": weight, "cap_pct": cap})

        fair_price: Any = None
        upside: Any = None
        try:
            fv = fair_value(ticker)
            fair_price = fv.get("fair_price")
            upside = fv.get("upside_pct")
            row_warnings.extend(fv.get("warnings", []))
        except ValueError as exc:
            row_warnings.append(str(exc))
        if zone == "distress":
            distress_zones.append(ticker)
        if upside is not None and upside >= CHEAP_UPSIDE_PCT:
            cheap_holdings.append({"ticker": ticker, "upside_pct": round(float(upside), 2)})

        rows.append(
            {
                "ticker": ticker,
                "lots": acc["lots"],
                "shares": round(shares, 4),
                "average_buy_price": round(average_buy, 4) if average_buy is not None else None,
                "price": round(price, 4),
                "price_source": "avg_buy" if ticker in fallback else "market",
                "market_value": round(value, 2),
                "cost_basis": round(cost, 2),
                "unrealized_pl_abs": round(value - cost, 2),
                "unrealized_pl_pct": round((value - cost) / cost * 100, 2) if cost > 0 else None,
                "current_weight_pct": round(weight, 2),
                "verdict": verdict_level,
                "max_weight_pct": cap,
                "headroom_pct": headroom,
                "altman_z_score": round(z, 3) if z is not None else None,
                "altman_zone": zone,
                "fair_value_price": fair_price,
                "upside_pct": round(float(upside), 2) if upside is not None else None,
                "warnings": row_warnings,
            }
        )

    rows.sort(key=lambda r: r["current_weight_pct"], reverse=True)
    warnings.extend(f"{r['ticker']}: {w}" for r in rows for w in r["warnings"])

    return {
        "positions": rows,
        "totals": {
            "tickers": len(rows),
            "lots": sum(r["lots"] for r in rows),
            "portfolio_value": round(portfolio_value, 2),
            "cost_basis": round(cost_total, 2),
            "unrealized_pl_abs": round(portfolio_value - cost_total, 2),
            "unrealized_pl_pct": (
                round((portfolio_value - cost_total) / cost_total * 100, 2)
                if cost_total > 0
                else None
            ),
        },
        "breaches": breaches,
        "distress_zones": distress_zones,
        "cheap_holdings": cheap_holdings,
        "non_buy_holdings": non_buy_holdings,
        "cheap_upside_threshold_pct": CHEAP_UPSIDE_PCT,
        "warnings": warnings,
    }
