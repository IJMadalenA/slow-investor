"""Scoreboard de ballenas (F56.d): señales históricas y alpha por filer.

Cuenta las señales emitidas por cada filer y calcula el retorno a +30d de
cada una usando los DailyPrice históricos (56.e.4 — el "bloqueado por datos"
era parcial: los precios históricos SÍ están; solo maduran con el tiempo).
Muestra actual: n≈4 señales maduras (Scion 2025Q3) — crece solo.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from apps.whales.models import FilerTransaction, WatchedFiler

MATURITY_DAYS = 30
PRICE_TOLERANCE_DAYS = 7


def _signal_returns(ticker: str, signal_date: date) -> dict[str, Any]:
    """Retorno de una señal a +30d: matured/pending según precios existentes.

    Entrada: cierre de DailyPrice más cercano a la fecha de señal (±7d).
    Salida: cierre a MATURITY_DAYS desde la entrada, o pending si aún no hay
    precio a esa fecha. Sin precios → pending con None.
    """
    from apps.market.models import DailyPrice

    def close_at(target: date) -> float | None:
        """Cierre más cercano a target dentro de ±tolerancia (lección 56.b)."""
        window = DailyPrice.objects.filter(
            company__ticker=ticker.upper(),
            trade_date__gte=target - timedelta(days=PRICE_TOLERANCE_DAYS),
            trade_date__lte=target + timedelta(days=PRICE_TOLERANCE_DAYS),
            close__isnull=False,
        )
        before = window.filter(trade_date__lte=target).order_by("-trade_date").first()
        after = window.filter(trade_date__gt=target).order_by("trade_date").first()
        candidates = [row for row in (before, after) if row is not None]
        if not candidates:
            return None
        closest = min(candidates, key=lambda row: abs((row.trade_date - target).days))
        return float(closest.close)

    entry = close_at(signal_date)
    if entry is None or entry <= 0:
        return {"status": "pending", "entry": None, "return_30d": None}
    maturity = signal_date + timedelta(days=MATURITY_DAYS)
    exit_close = close_at(maturity)
    if exit_close is None:
        return {"status": "pending", "entry": entry, "return_30d": None}
    return {
        "status": "matured",
        "entry": entry,
        "return_30d": round((exit_close - entry) / entry * 100, 2),
    }


def filer_scoreboard() -> list[dict[str, Any]]:
    """Señales acumuladas por filer activo, ordenadas por volumen de señales."""
    out: list[dict[str, Any]] = []
    for filer in WatchedFiler.objects.filter(active=True).order_by("name"):
        row: dict[str, Any] = {
            "filer": filer.name,
            "kind": filer.kind,
            "signals": 0,
            "detail": "",
        }
        if filer.kind == WatchedFiler.KIND_SUPERINVESTOR:
            from apps.whales.services.ingest_13f import quarters_delta

            deltas = quarters_delta(filer)
            positive = [d for d in deltas if d["action"] in ("NEW", "ADDED")]
            row["signals"] = len(positive)
            row["detail"] = (
                f"último trimestre {deltas[0]['quarter'] if deltas else '—'}: "
                f"{len(positive)} compras · {len(deltas) - len(positive)} salidas/reducciones"
            )
        elif filer.kind == WatchedFiler.KIND_POLITICIAN:
            txs = FilerTransaction.objects.filter(filer=filer)
            buys = txs.filter(side="BUY")
            row["signals"] = buys.count()
            returns = [_signal_returns(tx.ticker, tx.tx_date) for tx in buys.order_by("-tx_date")]
            matured = [r for r in returns if r["status"] == "matured"]
            row["signals_matured"] = len(matured)
            row["avg_return_30d"] = (
                round(sum(r["return_30d"] for r in matured) / len(matured), 2) if matured else None
            )
            row["detail"] = (
                f"{buys.count()} compras · {txs.filter(side='SELL').count()} ventas · "
                f"{len(matured)} maduras a 30d"
            )
        out.append(row)
    out.sort(key=lambda r: -r["signals"])
    return out
