"""ATR de J. Welles Wilder (Fase 58, Subsistema 1): puro, sin ORM.

True Range aísla el ruido estructural (gaps, fluctuaciones interdiarias) y el
suavizado RMA lo estabiliza. Es medición, no dinero: float interno. Los
consumidores (sizing) lo convierten a Decimal en la frontera.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise


def atr(rows: Sequence[dict], period: int = 14) -> float | None:
    """ATR de Wilder sobre velas OHLC ascendentes (la más antigua primero).

    TR_i = max(high-low, |high-prev_close|, |low-prev_close|). Semilla =
    media aritmética de los primeros `period` TR; después RMA:
    ATR = (prev*(period-1) + TR) / period.

    Devuelve None si hay menos de period+1 velas o si falta cualquier
    high/low/close: sin dato no hay aproximación.
    """
    if period < 1 or len(rows) < period + 1:
        return None
    trs: list[float] = []
    for prev, cur in pairwise(rows):
        if any(cur.get(k) is None or prev.get("close") is None for k in ("high", "low")):
            return None
        # Fase G (D-6): coerción explícita — strings numéricos del proveedor
        # se aceptan; basura no numérica lanza ValueError con el dato culpable
        # (el caller de producción alimenta floats de Postgres, pero el
        # contrato puro no explota con un mensaje críptico de float()).
        try:
            high, low = float(cur["high"]), float(cur["low"])
            prev_close = float(prev["close"])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"vela no numérica en serie ATR: {cur!r} / {prev!r}") from exc
        # Fase D (D-2, volatilidad veraz): una vela imposible (low > high,
        # precios no positivos) es PEOR que un dato ausente — contamina la RMA
        # durante todo el suavizado. Aborto limpio, como los datos insuficientes.
        if low <= 0 or high <= 0 or prev_close <= 0 or low > high:
            return None
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    value = sum(trs[:period]) / period
    for tr in trs[period:]:
        value = (value * (period - 1) + tr) / period
    return value
