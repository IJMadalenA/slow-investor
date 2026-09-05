"""Cartera espejo (A.2+) — SOLO LECTURA por decreto del operador.

Cruza posiciones reales de Alpaca con blueprints FILLED, en memoria.
Inmutabilidad absoluta: cero escrituras en DB (sin SystemEvent, sin
Position — Fase 52). Las anomalías se exhiben, jamás se corrigen
algorítmicamente: la decisión es del operador.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from apps.broker.alpaca_service import AlpacaService
from apps.tactics.models import TradeBlueprint

logger = logging.getLogger(__name__)


def run_mirror(service: AlpacaService | None = None) -> dict[str, Any]:
    """Reporte en memoria: posiciones Alpaca vs blueprints FILLED por ticker.

    - positions: reconciliadas (qty de múltiples pólizas sumadas por ticker,
      precio medio ponderado, OCOs vivos, P&L del broker).
    - unknown: posiciones Alpaca sin blueprint (compras manuales del
      operador desde el dashboard).
    - mismatched: blueprints FILLED sin posición real (posible salida aún
      sin resolver).
    """
    svc = service or AlpacaService()
    # L2-A1: solo cierra quien crea — el servicio inyectado es del caller
    # (el dashboard lo reutiliza para la cuenta tras el espejo).
    owns = service is None
    try:
        return _snapshot(svc)
    finally:
        if owns:
            svc.close()


def _snapshot(svc: AlpacaService) -> dict[str, Any]:
    positions: dict[str, dict[str, Any]] = {p["symbol"]: p for p in svc.get_positions()}

    grouped: dict[str, dict[str, Any]] = {}
    # Ronda 6 (R6-1): una póliza RESUELTA (OCO ejecutado) es historia con su
    # evento inmutable — jamás cartera ni anomalía. Sin el filtro, la primera
    # salida real delataría "SIN POSICIÓN" en falso para siempre.
    for bp in TradeBlueprint.objects.filter(
        order_status=TradeBlueprint.OrderStatus.FILLED, oco_resolved_at__isnull=True
    ).select_related("outcome__verdict__company"):
        ticker = bp.outcome.verdict.company.ticker
        qty = bp.broker_filled_qty or Decimal("0")
        price = bp.broker_filled_avg_price or Decimal("0")
        row = grouped.setdefault(ticker, {"qty": Decimal("0"), "cost": Decimal("0"), "ocos": []})
        row["qty"] += qty
        row["cost"] += qty * price
        if bp.broker_oco_order_id:
            row["ocos"].append({"id": str(bp.broker_oco_order_id), "status": bp.broker_oco_status})

    positions_out: list[dict[str, Any]] = []
    mismatched: list[dict[str, Any]] = []
    for ticker, row in sorted(grouped.items()):
        alpaca = positions.get(ticker)
        entry: dict[str, Any] = {
            "ticker": ticker,
            "blueprint_qty": row["qty"],
            "avg_entry_price": row["cost"] / row["qty"] if row["qty"] else None,
            "alpaca_qty": alpaca["qty"] if alpaca else Decimal("0"),
            "match": alpaca is not None and alpaca["qty"] == row["qty"],
            "current_price": alpaca["current_price"] if alpaca else None,
            "unrealized_pl": alpaca["unrealized_pl"] if alpaca else None,
            "unrealized_plpc": alpaca["unrealized_plpc"] if alpaca else None,
            "market_value": alpaca["market_value"] if alpaca else None,
            "cost_basis": alpaca["cost_basis"] if alpaca else None,
            "ocos": row["ocos"],
        }
        positions_out.append(entry)
        if not entry["match"]:
            mismatched.append(entry)

    unknown: list[dict[str, Any]] = []
    for symbol in sorted(positions):
        if symbol not in grouped:
            p = positions[symbol]
            unknown.append(
                {
                    "symbol": symbol,
                    "qty": p["qty"],
                    "avg_entry_price": p["avg_entry_price"],
                    "current_price": p["current_price"],
                    "unrealized_pl": p["unrealized_pl"],
                    "unrealized_plpc": p["unrealized_plpc"],
                    "market_value": p["market_value"],
                    "cost_basis": p["cost_basis"],
                }
            )

    return {
        "positions": positions_out,
        "unknown": unknown,
        "mismatched": mismatched,
        "total": len(positions),
    }
