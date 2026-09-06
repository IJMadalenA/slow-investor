"""Tests del dimensionamiento geométrico (Fase 58, Subsistemas 2-5).

Leyes inquebrantables: el tamaño es consecuencia de la distancia al SL; el
TP jamás supera el fair_value; Decimal y ROUND_DOWN siempre; el calor de
cartera aborta matemáticamente.
"""

from __future__ import annotations

from decimal import Decimal

from apps.tactics.services import sizing as mod
from apps.tactics.services.sizing import size_position

D = Decimal


def _size(**kw):
    """Llamada con valores por defecto sanos (cada test sobreescribe lo que importa)."""
    base = {
        "entry": D("100.0000"),
        "atr_value": 2.5,
        "fair_value": D("120.0000"),
        "equity": D("10000.00"),
        "weight_cap_pct": D("5.00"),
    }
    base.update(kw)
    return size_position(**base)  # ty: ignore[invalid-argument-type]


def test_happy_path_hand_computed() -> None:
    """SL=95 (2xATR), TP=107.5 (1.5R), cap 5% → 5 acciones, riesgo 25.00."""
    r = _size()
    assert r.abort_reason is None
    assert r.sl_price == D("95.0000")
    assert r.stop_distance == D("5.0000")
    assert r.tp_price == D("107.5000")
    assert r.shares == 5
    assert r.capital_at_risk == D("25.00")
    assert r.position_value == D("500.00")


def test_weight_cap_limits_size_below_risk_size() -> None:
    """Riesgo 1% = 100 → 20 acciones; cap 3% = 300 → 3 acciones. El cap manda."""
    r = _size(weight_cap_pct=D("3.00"))
    assert r.abort_reason is None
    assert r.shares == 3


def test_shares_always_round_down() -> None:
    """Jamás redondear hacia arriba el capital en riesgo: floor matemático.

    Riesgo 10.00 / stop 3.00 = 3.33 → 3 acciones (3.333→3, nunca 4).
    """
    r = _size(atr_value=1.5, weight_cap_pct=D("100.00"), risk_pct=D("0.10"))
    assert r.abort_reason is None
    assert r.stop_distance == D("3.0000")
    assert r.shares == 3
    assert r.capital_at_risk == D("9.00")  # ≤ 10.00, la asimetría intacta


def test_capital_at_risk_never_exceeds_budget() -> None:
    """Invariantes de asimetría: riesgo realizado ≤ presupuesto, valor ≤ cap."""
    r = _size()
    budget = _size().capital_at_risk
    assert r.capital_at_risk <= budget
    assert r.position_value <= D("500.00")


def test_teleological_gate_aborts_when_tp_exceeds_fair_value() -> None:
    """REGLA MAESTRA: TP técnico 107.5 > fair_value 105 → aborto por margen."""
    r = _size(fair_value=D("105.0000"))
    assert r.abort_reason is not None
    assert "falta de margen de seguridad" in r.abort_reason
    assert "107.5000" in r.abort_reason
    assert "105.0000" in r.abort_reason


def test_tp_exactly_at_fair_value_passes() -> None:
    """TP == fair_value: el techo es inclusivo (≤), no estricto."""
    r = _size(fair_value=D("107.5000"))
    assert r.abort_reason is None
    assert r.tp_price == D("107.5000")


def test_no_fair_value_aborts() -> None:
    """Doctrina: sin ancla fundamental no hay operación, jamás especulación."""
    r = _size(fair_value=None)
    assert r.abort_reason == "sin ancla fundamental"


def test_no_atr_aborts() -> None:
    r = _size(atr_value=None)
    assert r.abort_reason == "sin ATR: datos de precios insuficientes"


def test_degenerate_atr_aborts() -> None:
    r = _size(atr_value=0.0)
    assert r.abort_reason is not None
    assert "volatilidad degenerada" in r.abort_reason


def test_invalid_entry_aborts() -> None:
    r = _size(entry=D("0"))
    assert r.abort_reason is not None
    assert "entrada" in r.abort_reason


def test_heat_limit_aborts_when_portfolio_is_hot() -> None:
    """Calor en dinero al techo (6% de 10000 = 600): nada nuevo hasta que madure."""
    r = _size(heat_used=D("600.00"))
    assert r.abort_reason is not None
    assert "calor de cartera" in r.abort_reason


def test_heat_room_clamps_size() -> None:
    """Hueco de calor 600-550=50 / stop 5 → 10 acciones máximo (cap neutro)."""
    r = _size(heat_used=D("550.00"), weight_cap_pct=D("100.00"))
    assert r.abort_reason is None
    assert r.shares == 10
    assert r.capital_at_risk == D("50.00")


def test_tiny_cap_zero_shares_aborts() -> None:
    """Cap minúsculo: 0 acciones dimensionables → aborto, nunca ajuste silencioso."""
    r = _size(equity=D("10.00"))
    assert r.abort_reason is not None
    assert "sin acciones dimensionables" in r.abort_reason


def test_invalid_equity_aborts() -> None:
    r = _size(equity=D("0"))
    assert r.abort_reason == "equity inválido"


def test_zero_atr_multiple_zero_stop_aborts() -> None:
    """Múltiplo nulo: sin distancia al stop no hay póliza que dimensionar."""
    r = _size(atr_multiple=D("0.00"))
    assert r.abort_reason is not None
    assert "distancia al stop" in r.abort_reason


def test_payload_roundtrip() -> None:
    from apps.tactics.services.sizing import results_to_payload

    r = _size()
    p = results_to_payload(r)
    assert p["shares"] == 5
    assert p["sl_price"] == D("95.0000")
    assert p["abort_reason"] is None


# --- remediación review F58 -------------------------------------------------


def test_floor_ratio_exact_integer_arithmetic() -> None:
    """El cociente se calcula sobre enteros escalados: sin contexto Decimal.

    Caso trampa: cociente no terminante (10/3=3.33) y cociente exacto (100/5=20).
    """
    from apps.tactics.services.sizing import _floor_ratio

    assert _floor_ratio(D("10.00"), D("3.0000")) == 3
    assert _floor_ratio(D("100.00"), D("5.0000")) == 20
    assert _floor_ratio(D("0.02"), D("0.0001")) == 200
    assert _floor_ratio(D("0.01"), D("0.0001")) == 100


def test_non_terminating_quotient_never_rounds_up() -> None:
    """Cociente no terminante 3.398 → 3 acciones, jamás 4; asimetría intacta."""
    r = _size(risk_pct=D("0.1699"), weight_cap_pct=D("100.00"))
    assert r.abort_reason is None
    assert r.shares == 3
    assert r.capital_at_risk == D("15.00")  # ≤ 16.99, la asimetría intacta


# --- Fase D (D-3/D-4): ATR almacenado = ATR usado; denominador blindado ------


def test_floor_ratio_zero_denominator_returns_zero() -> None:
    assert mod._floor_ratio(Decimal("100.00"), Decimal("0")) == 0
    assert mod._floor_ratio(Decimal("100.00"), Decimal("0.0000")) == 0


def test_floor_ratio_negative_denominator_returns_zero() -> None:
    assert mod._floor_ratio(Decimal("100.00"), Decimal("-1.0000")) == 0


def test_rounded_atr_is_honored_as_given() -> None:
    """D-3: sizing honra el ATR tal cual llega (el caller congela 4dp)."""
    result = mod.size_position(
        entry=Decimal("100.0000"),
        atr_value=Decimal("1.2345"),
        fair_value=Decimal("200.0000"),
        equity=Decimal("10000.00"),
        weight_cap_pct=Decimal("80.00"),
    )
    assert result.abort_reason is None
    assert result.sl_price == Decimal("97.5310")


# --- B.3: Sizing Aristocrático — buckets doctrinales, clamp único ---------------


def test_dynamic_risk_pct_table():
    """Tabla doctrinal congelada: nivel x descuento x momentum → dosis."""
    from decimal import Decimal

    from apps.tactics.services.sizing import dynamic_risk_pct

    casos = [
        # (nivel, descuento_pct, momentum_r20_pct, esperado)
        ("STRONG_BUY", 45, 20, Decimal("2.00")),  # 1.5x1.25x1.2=2.25 → clamp
        ("STRONG_BUY", 15, 0, Decimal("1.50")),  # 1.5x1.00x1.00
        ("STRONG_BUY", 10, 0, Decimal("1.35")),  # 1.5x0.90x1.00
        ("BUY", 30, 20, Decimal("1.32")),  # 1.0x1.10x1.20
        ("BUY", 30, 0, Decimal("1.10")),  # 1.0x1.10x1.00
        ("BUY", 30, -5, Decimal("0.94")),  # 1.0x1.10x0.85=0.935 → 2dp
        ("BUY", 5, 0, Decimal("0.90")),  # 1.0x0.90x1.00
        ("BUY", 30, None, Decimal("1.10")),  # sin datos → neutro
        ("SPECULATIVE_BUY", 5, -20, Decimal("0.50")),  # 0.5x0.9x0.85=0.38 → clamp
        ("SPECULATIVE_BUY", 45, 20, Decimal("0.75")),  # 0.5x1.25x1.20
        ("NIVEL_DESCONOCIDO", 30, 0, Decimal("0.55")),  # base SPEC(0.5)x1.10x1.00
    ]
    for level, discount, momentum, expected in casos:
        assert dynamic_risk_pct(level, Decimal(discount), momentum) == expected, (
            f"{level} {discount}% {momentum}% → {expected}"
        )


def test_dynamic_risk_pct_bounds():
    """El clamp rígido: jamás bajo 0.5 ni sobre 2.0 con entradas extremas."""
    from decimal import Decimal

    from apps.tactics.services.sizing import dynamic_risk_pct

    assert dynamic_risk_pct("STRONG_BUY", Decimal("90"), 99) == Decimal("2.00")
    assert dynamic_risk_pct("SPECULATIVE_BUY", Decimal("0"), -99) == Decimal("0.50")


def test_dynamic_risk_changes_position_size():
    """La dosis manda: mismo blueprint, STRONG(2%) dobla acciones vs SPEC(0.5%)."""
    from decimal import Decimal

    from apps.tactics.services.sizing import size_position

    kwargs = {
        "entry": Decimal("40.0000"),
        "atr_value": Decimal("2.0000"),
        "fair_value": Decimal("50.0000"),
        "equity": Decimal("100000.00"),
        "weight_cap_pct": Decimal("25.00"),  # el cap no ata: la dosis manda
        "heat_used": Decimal("0"),
    }
    strong = size_position(**kwargs, risk_pct=Decimal("2.00"))
    spec = size_position(**kwargs, risk_pct=Decimal("0.50"))
    # floor(2000/4.00)=500 vs floor(500/4.00)=125 — presupuesto 4x, dosis real
    assert strong.shares == 500
    assert spec.shares == 125
    assert strong.capital_at_risk == Decimal("2000.00")
    assert spec.capital_at_risk == Decimal("500.00")
