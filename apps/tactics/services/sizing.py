"""Dimensionamiento geométrico (Fase 58, Subsistemas 2-5): puro, sin ORM.

La regla de oro: EL TAMAÑO ES CONSECUENCIA DE LA DISTANCIA AL STOP, NUNCA AL
REVÉS. Todas las matemáticas monetarias son Decimal con ROUND_DOWN — jamás
se redondea hacia arriba el capital en riesgo. Cada ley puede abortar; un
aborto es una operación denegada, nunca un ajuste silencioso.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from typing import Any

# Parámetros firmados por el operador (Fase 58). ponytail: constantes de
# doctrina; si algún día dependen del perfil de riesgo, moverlas a settings.
RISK_PCT = Decimal("1.00")  # riesgo por operación: 1% del equity (Van Tharp)
ATR_PERIOD = 14
ATR_MULTIPLE = Decimal("2.00")  # SL = entrada - 2xATR
RR_MIN = Decimal("1.5")  # asimetría mínima exigida
PORTFOLIO_HEAT_MAX_PCT = Decimal("6.00")  # calor máximo de cartera (ruina sistémica)


@dataclass(frozen=True)
class SizingResult:
    """Resultado del cruce de leyes. Si abort_reason no es None, no hay operación."""

    shares: int = 0
    sl_price: Decimal | None = None
    stop_distance: Decimal | None = None
    tp_price: Decimal | None = None
    capital_at_risk: Decimal | None = None
    position_value: Decimal | None = None
    abort_reason: str | None = None


def _abort(reason: str) -> SizingResult:
    return SizingResult(abort_reason=reason)


def _floor2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def _floor4(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.0001"), rounding=ROUND_DOWN)


def _shares_floor(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_DOWN))


def size_position(
    *,
    entry: Decimal,
    atr_value: float | None,
    fair_value: Decimal | None,
    equity: Decimal,
    weight_cap_pct: Decimal,
    risk_pct: Decimal = RISK_PCT,
    atr_multiple: Decimal = ATR_MULTIPLE,
    rr_min: Decimal = RR_MIN,
    heat_used: Decimal = Decimal("0.00"),
    heat_max_pct: Decimal = PORTFOLIO_HEAT_MAX_PCT,
) -> SizingResult:
    """Aplica las leyes Risk-First en orden y devuelve el blueprint numérico.

    Leyes: (1) SL geométrico = entrada - múltiploxATR, inmutable; (2) distancia
    al stop > 0; (3) techo teleológico: TP = entrada + rr_minxdistancia jamás
    supera el fair_value fundamental; (4) sizing = floor(riesgo/distancia);
    (5) freno por peso máximo del nivel de veredicto; (6) freno de calor de
    cartera. Cualquier violación aborta.
    """
    if atr_value is None:
        return _abort("sin ATR: datos de precios insuficientes")
    if entry <= 0:
        return _abort("precio de entrada inválido")
    if equity <= 0:
        return _abort("equity inválido")
    if Decimal(str(atr_value)) <= 0:
        return _abort("volatilidad degenerada: ATR nulo o negativo")

    # Subsistema 2: SL inmutable. Nadie que llame puede manipularlo: se deriva.
    sl_price = _floor4(entry - atr_multiple * Decimal(str(atr_value)))
    stop_distance = _floor4(entry - sl_price)
    if stop_distance <= 0:
        return _abort("volatilidad degenerada: la distancia al stop no es positiva")

    # Subsistema 5: Cruce Teleológico. La técnica jamás supera al fundamental.
    if fair_value is None:
        return _abort("sin ancla fundamental")
    tp_price = _floor4(entry + rr_min * stop_distance)
    if tp_price > fair_value:
        return _abort(
            f"falta de margen de seguridad: TP técnico {tp_price} supera fair value {fair_value}"
        )

    risk_budget = _floor2(equity * risk_pct / Decimal("100"))
    shares = _shares_floor(Decimal(risk_budget) / stop_distance)
    cap_value = _floor2(equity * weight_cap_pct / Decimal("100"))
    shares = min(shares, _shares_floor(cap_value / entry))

    heat_room = _floor2(equity * (heat_max_pct - heat_used) / Decimal("100"))
    if heat_room <= 0:
        return _abort(f"límite de calor de cartera alcanzado ({heat_used}% de {heat_max_pct}%)")
    shares = min(shares, _shares_floor(heat_room / stop_distance))

    if shares < 1:
        return _abort("sin acciones dimensionables: riesgo, cap o calor no alcanzan para 1 acción")

    capital_at_risk = _floor2(Decimal(shares) * stop_distance)
    assert capital_at_risk <= risk_budget, "asimetría violada: riesgo > presupuesto"
    assert capital_at_risk <= heat_room, "asimetría violada: riesgo > hueco de calor"
    assert capital_at_risk <= cap_value, "asimetría violada: valor > cap del nivel"
    return SizingResult(
        shares=shares,
        sl_price=sl_price,
        stop_distance=stop_distance,
        tp_price=tp_price,
        capital_at_risk=capital_at_risk,
        position_value=_floor2(Decimal(shares) * entry),
    )


def results_to_payload(result: SizingResult) -> dict[str, Any]:
    """Serializa el resultado para persistencia/JSON conservando Decimal."""
    return {
        "shares": result.shares,
        "sl_price": result.sl_price,
        "stop_distance": result.stop_distance,
        "tp_price": result.tp_price,
        "capital_at_risk": result.capital_at_risk,
        "position_value": result.position_value,
        "abort_reason": result.abort_reason,
    }
