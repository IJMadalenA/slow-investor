"""Ajuste total-return de precios a partir del historial de dividendos.

`close` ya viene ajustado por splits del proveedor; el dividendo no está
incorporado. El factor se aplica hacia atrás: cada pago reduce los cierres
anteriores a su fecha ex, nunca los posteriores.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable
from datetime import date

Price = tuple[date, float]
Dividend = tuple[date, float]


def adjusted_closes(prices: Iterable[Price], dividends: Iterable[Dividend]) -> list[Price]:
    """Devuelve (fecha, cierre ajustado) en el mismo orden ascendente de entrada.

    Un dividendo cuya fecha ex no sea sesión se imputa al último cierre
    anterior. Si el importe es degenerado (<=0 o >= cierre) se ignora: el
    factor jamás cruza cero.
    """
    rows = [(d, float(close)) for d, close in prices]
    if not rows:
        return []
    dates = [d for d, _ in rows]
    by_date: dict[date, float] = {}
    for ex_date, amount in dividends:
        idx = bisect_right(dates, ex_date) - 1
        if idx < 0 or amount <= 0:
            continue
        by_date[dates[idx]] = by_date.get(dates[idx], 0.0) + float(amount)

    factor = 1.0
    out: list[Price] = []
    for trade_date, close in reversed(rows):
        out.append((trade_date, close * factor))
        amount = by_date.get(trade_date, 0.0)
        if 0 < amount < close:
            factor *= 1 - amount / close
    out.reverse()
    return out
