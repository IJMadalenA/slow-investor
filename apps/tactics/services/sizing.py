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
# Reapertura Táctica (decreto 2026-09-07): la entrada de valor ya no nace en
# el subsuelo (FV - 3xATR, inalcanzable). Nace una pizca bajo el precio de
# mercado para cazar el dip intradiario. El margen de seguridad lo impone la
# compuerta precio < FV y la Ley 3 (TP ≤ FV), no el lugar de la LIMIT.
ENTRY_DIP_ATR = Decimal("0.50")  # LIMIT = precio - 0.5xATR
PORTFOLIO_HEAT_MAX_PCT = Decimal("6.00")  # calor máximo de cartera (ruina sistémica)

# --- B.3: Sizing Aristocrático — buckets doctrinales congelados (RFC 2026-09) ---
# Funciones continuas JAMÁS: buckets deterministas, auditables, mutables solo
# por decreto (cambiar 3 constantes en 2027 = cambiar 3 líneas de este bloque).
RISK_FLOOR = Decimal("0.50")  # dosis mínima: SPECULATIVE contracorriente
RISK_CEIL = Decimal("2.00")  # dosis máxima: STRONG con foso y tendencia
RISK_BASE_BY_LEVEL = {
    "STRONG_BUY": Decimal("1.50"),
    "BUY": Decimal("1.00"),
    "SPECULATIVE_BUY": Decimal("0.50"),
}
# descuento DCF (brecha fair_value↔entry sobre fair_value): ≥umbral → mult
MARGIN_BUCKETS = [
    (Decimal("40"), Decimal("1.25")),
    (Decimal("25"), Decimal("1.10")),
    (Decimal("15"), Decimal("1.00")),
    (Decimal("0"), Decimal("0.90")),
]
# momentum 20d: >15 confirmado; 0..15 neutro; <0 contracorriente; None → 1.00
MOMENTUM_STRONG = (Decimal("15"), Decimal("1.20"))
MOMENTUM_NEUTRAL = (Decimal("0"), Decimal("1.00"))
MOMENTUM_COUNTER = Decimal("0.85")
MOMENTUM_UNKNOWN = Decimal("1.00")


def _margin_mult(discount_pct: Decimal) -> Decimal:
    for threshold, mult in MARGIN_BUCKETS:
        if discount_pct >= threshold:
            return mult
    return MARGIN_BUCKETS[-1][1]


def _momentum_mult(momentum_r20: float | None) -> Decimal:
    if momentum_r20 is None:
        return MOMENTUM_UNKNOWN
    if momentum_r20 > float(MOMENTUM_STRONG[0]):
        return MOMENTUM_STRONG[1]
    if momentum_r20 >= float(MOMENTUM_NEUTRAL[0]):
        return MOMENTUM_NEUTRAL[1]
    return MOMENTUM_COUNTER


def dynamic_risk_pct(level: str, discount_pct: Decimal, momentum_r20: float | None) -> Decimal:
    """Dosis aristocrática: base por nivel x margen DCF x momentum, con un
    único clamp [0.5, 2.0]. El heat 6% global manda por encima (ley 6 de
    size_position): el aristócrata obedece el presupuesto de cartera.
    Nivel desconocido → dosis SPECULATIVE (conservación por defecto)."""
    base = RISK_BASE_BY_LEVEL.get(level, RISK_BASE_BY_LEVEL["SPECULATIVE_BUY"])
    risk = base * _margin_mult(discount_pct) * _momentum_mult(momentum_r20)
    # clamp primero, quantize después: la multiplicación Decimal acumula
    # escala (1.00x1.10=1.1000) — la dosis vive a 2dp (1bp de granularidad)
    # y jamás viola max_digits del campo persistido.
    return min(max(risk, RISK_FLOOR), RISK_CEIL).quantize(Decimal("0.01"))


_SCALE = Decimal(10_000)  # granularidad máxima de los campos monetarios (4dp)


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


def _floor_ratio(money: Decimal, price: Decimal) -> int:
    """Cociente entero exacto floor(money / price) por aritmética entera.

    `money` llega con 2 decimales y `price` con 4: multiplicar ambos por
    10^4 los vuelve enteros exactos y la división entera es el floor real,
    sin depender del contexto de precisión Decimal. Fase D (D-4): precio
    no positivo → 0 (los callers validan, la función no explota jamás).
    """
    if price <= 0:
        return 0
    return int(money * _SCALE) // int(price * _SCALE)


def size_position(
    *,
    entry: Decimal,
    atr_value: float | Decimal | None,
    fair_value: Decimal | None,
    equity: Decimal,
    weight_cap_pct: Decimal,
    risk_pct: Decimal = RISK_PCT,
    atr_multiple: Decimal = ATR_MULTIPLE,
    rr_min: Decimal = RR_MIN,
    heat_used: Decimal = Decimal("0.00"),  # dinero: suma de capital_at_risk vivo
    heat_max_pct: Decimal = PORTFOLIO_HEAT_MAX_PCT,
) -> SizingResult:
    """Aplica las leyes Risk-First en orden y devuelve el blueprint numérico.

    Leyes: (1) SL geométrico = entrada - múltiploxATR, inmutable; (2) distancia
    al stop > 0; (3) techo teleológico: TP = entrada + rr_minxdistancia jamás
    supera el fair_value fundamental; (4) sizing = floor(riesgo/distancia);
    (5) freno por peso máximo del nivel de veredicto; (6) freno de calor de
    cartera. Cualquier violación aborta. Fase D (D-3): el caller pasa el ATR
    ya redondeado (Decimal 4dp) que se almacenará — lo usado = lo auditado.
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
    if sl_price <= 0:
        # Fase O (entry de valor): con el LIMIT despejado hacia el ancla, la
        # entrada puede caer tanto que el stop 2xATR queda bajo cero — orden
        # imposible (no existen precios negativos). Abort con nombre propio.
        return _abort(
            "ABORTED_BY_RISK: volatilidad incompatible - el stop 2xATR cae "
            "por debajo de cero con una entrada de valor"
        )

    # Subsistema 5: Cruce Teleológico. La técnica jamás supera al fundamental.
    if fair_value is None:
        return _abort("sin ancla fundamental")
    tp_price = _floor4(entry + rr_min * stop_distance)
    if tp_price > fair_value:
        return _abort(
            f"falta de margen de seguridad: TP técnico {tp_price} supera fair value {fair_value}"
        )

    risk_budget = _floor2(equity * risk_pct / Decimal("100"))
    cap_value = _floor2(equity * weight_cap_pct / Decimal("100"))
    # El heat llega en DINERO (suma de capital_at_risk vivo); el techo en %.
    # Mismo unidad para ambos: techo monetario = equity x heat_max_pct.
    heat_max_money = _floor2(equity * heat_max_pct / Decimal("100"))
    heat_room = _floor2(heat_max_money - heat_used)
    if heat_room <= 0:
        return _abort(
            "límite de calor de cartera alcanzado "
            f"(riesgo abierto {heat_used} de máximo {heat_max_money})"
        )

    # División entera EXACTA: los dos operandos son Decimal de granularidad
    # fija (dinero 2dp, precios 4dp), así que el cociente se calcula sobre
    # enteros escalados — jamás depende del contexto de precisión Decimal y
    # un cociente verdadero 16.999...9 no puede redondear a 17.
    shares = _floor_ratio(risk_budget, stop_distance)
    shares = min(shares, _floor_ratio(cap_value, entry))
    shares = min(shares, _floor_ratio(heat_room, stop_distance))

    if shares < 1:
        return _abort("sin acciones dimensionables: riesgo, cap o calor no alcanzan para 1 acción")

    capital_at_risk = _floor2(Decimal(shares) * stop_distance)
    if (
        capital_at_risk > risk_budget
    ):  # pragma: no cover - inalcanzable: min() sobre el propio presupuesto
        raise ArithmeticError("asimetría violada: riesgo realizado > presupuesto")
    if capital_at_risk > heat_room:  # pragma: no cover - inalcanzable: heat clampa antes
        raise ArithmeticError("asimetría violada: riesgo realizado > hueco de calor")
    if capital_at_risk > cap_value:  # pragma: no cover - inalcanzable: cap clampa antes
        raise ArithmeticError("asimetría violada: riesgo realizado > cap del nivel")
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
