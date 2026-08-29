"""Tests del ATR de Wilder (Fase 58, Subsistema 1): volatilidad estructural."""

from __future__ import annotations

import pytest

from apps.tactics.services.atr import atr


def _row(high: float, low: float, close: float) -> dict:
    return {"high": high, "low": low, "close": close}


def test_wilder_atr_hand_computed() -> None:
    """Serie de 4 velas con gaps: TR = max(H-L, |H-prevC|, |L-prevC|).

    TR1=1.5 (gap up), TR2=0.7, TR3=2.0 (gap down) → seed=1.4.
    """
    rows = [
        _row(10.0, 9.0, 9.5),
        _row(11.0, 10.0, 10.5),
        _row(10.5, 9.8, 10.0),
        _row(12.0, 11.5, 11.8),
    ]
    assert atr(rows, period=3) == pytest.approx(1.4)


def test_wilder_smoothing_converges_after_seed() -> None:
    """La RMA de Wilder: ATR = (prev*(n-1) + TR) / n.

    Con el TR4=0.7 del ejemplo: (1.4*2 + 0.7) / 3 = 1.1666...
    """
    rows = [
        _row(10.0, 9.0, 9.5),
        _row(11.0, 10.0, 10.5),
        _row(10.5, 9.8, 10.0),
        _row(12.0, 11.5, 11.8),
        _row(12.5, 11.9, 12.2),
    ]
    assert atr(rows, period=3) == pytest.approx(3.5 / 3)


def test_insufficient_rows_returns_none() -> None:
    """Menos de period+1 velas: no hay ATR, no hay aproximación."""
    rows = [_row(10.0, 9.0, 9.5), _row(11.0, 10.0, 10.5)]
    assert atr(rows, period=3) is None
    assert atr(rows, period=0) is None  # periodo degenerado


def test_null_fields_return_none() -> None:
    """Ausencia de dato no es corrupción: sin OHLC completo, None."""
    rows = [
        _row(10.0, 9.0, 9.5),
        _row(11.0, 10.0, 10.5),
        _row(10.5, 9.8, 10.0),
        _row(None, 11.5, 11.8),  # ty: ignore[invalid-argument-type]
    ]
    assert atr(rows, period=3) is None


def test_zero_range_consecutive_closes_give_zero_atr() -> None:
    """Velas idénticas: ATR cero (el sizing aborta por volatilidad degenerada)."""
    rows = [_row(10.0, 10.0, 10.0)] * 5
    assert atr(rows, period=3) == 0.0
