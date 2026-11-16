"""Estrategia v2: score point-in-time, gate, sizing y simulación de salidas.

La estrategia es deliberadamente simple y auditable: factores con IC positivo
en el diagnóstico de Fase 1, filtros duros y salidas ATR. No toca el broker.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

from django.db.models import Avg, Count, F

from apps.filings.models import Company
from apps.fundamentals.services.point_in_time import factor_snapshot_as_of
from apps.market.models import DailyPrice
from apps.market.services.earnings import earnings_blackout as event_blackout
from apps.market.services.fair_value import sector_key
from apps.supply_chain.services.alpha import spy_regime

V2_RISK_PCT = 0.5
V2_ATR_MULTIPLE = 2.75
V2_RR = 2.0
V2_MAX_POSITION_PCT = 10.0
V2_MAX_GROSS_PCT = 50.0
V2_MAX_POSITIONS = 10
V2_MIN_PRICE = 5.0
V2_MIN_ADV = 2_000_000.0
V2_MIN_MCAP = 2_000_000_000.0
V2_SCORE_MIN = 40.0
V2_SLIPPAGE = 0.0005
V2_TIME_STOP = 20
V2_NOTIONAL = 10_000.0
SCORE_FACTORS = ("altman", "momentum_6m", "gross_margin", "fcf_margin", "size_log", "adv20")


def adjusted_bar(row: dict[str, Any]) -> dict[str, Any]:
    """OHLC ajustado por split/dividendo usando adj_close/close del mismo día.

    El motor simula retornos totales; `close` crudo solo sirve para liquidez y
    market cap. Si falta adj_close, se usa el bruto (sin inventar factor).
    """
    close = row.get("close")
    adj = row.get("adj_close")
    if close and adj and float(close) > 0:
        ratio = float(adj) / float(close)
        out = dict(row)
        for key in ("open", "high", "low"):
            value = row.get(key)
            out[key] = float(value) * ratio if value is not None else None
        out["close"] = float(adj)
        out["raw_open"] = row.get("open")
        out["raw_close"] = row.get("close")
        return out
    return dict(row)


def fair_value_for_bar(fair_value: float | None, bar: dict[str, Any]) -> float | None:
    """Convierte fair value (base close cruda) a la base ajustada de la entrada."""
    if fair_value is None:
        return None
    raw = bar.get("raw_open") or bar.get("raw_close")
    adjusted = bar.get("open") or bar.get("close")
    if raw is not None and adjusted is not None and float(raw) > 0:
        return float(fair_value) * float(adjusted) / float(raw)
    return float(fair_value)


def adv20(company_id: int, as_of: date) -> float | None:
    rows = DailyPrice.objects.filter(
        company_id=company_id,
        trade_date__lte=as_of,
        trade_date__gte=as_of - timedelta(days=45),
        close__gt=0,
        volume__gt=0,
    ).values("close", "volume")
    values = [float(row["close"]) * float(row["volume"]) for row in rows]
    return sum(values) / len(values) if len(values) >= 15 else None


def factor_row(company: Company, as_of: date, adv: float | None = None) -> dict[str, Any] | None:
    snapshot = factor_snapshot_as_of(company, as_of)
    if not snapshot:
        return None
    price = snapshot.get("price")
    margin = snapshot.get("valuation_margin")
    fair_value = (
        float(price) * (1 + float(margin))
        if price is not None and margin is not None and float(price) > 0
        else None
    )
    sector = company.sector or sector_key(company)
    row: dict[str, Any] = {
        "company_id": company.id,
        "ticker": company.ticker,
        "sector": "Unknown" if sector == "unknown" else sector,
        **snapshot,
        "fair_value": fair_value,
        "adv20": adv if adv is not None else adv20(company.id, as_of),
    }
    return row


def _percentile(values: list[float], value: float) -> float:
    if len(values) < 2:
        return 0.5
    return sum(1 for item in values if item <= value) / len(values)


def score_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Percentil cross-sectional por factor; media de percentiles = score 0-100."""
    for factor in SCORE_FACTORS:
        present = [float(row[factor]) for row in rows if row.get(factor) is not None]
        for row in rows:
            value = row.get(factor)
            row[f"pct_{factor}"] = _percentile(present, float(value)) if value is not None else 0.5
    for row in rows:
        pcts = [row[f"pct_{factor}"] for factor in SCORE_FACTORS]
        row["score"] = round(sum(pcts) / len(pcts) * 100, 2)
    return rows


def earnings_blackout(company: Company, as_of: date) -> bool:
    """Calendario real; si no hay evento, cae al proxy de Filing."""
    return event_blackout(company, as_of)


def gate_row(row: dict[str, Any], regime: str | None) -> dict[str, Any]:
    reasons: list[str] = []
    price = row.get("price")
    if price is None or float(price) < V2_MIN_PRICE:
        reasons.append(f"price<{V2_MIN_PRICE}")
    adv = row.get("adv20")
    if adv is None or float(adv) < V2_MIN_ADV:
        reasons.append(f"adv20<{V2_MIN_ADV:.0f}")
    mcap = row.get("market_cap")
    if mcap is None or float(mcap) < V2_MIN_MCAP:
        reasons.append(f"mcap<{V2_MIN_MCAP:.0f}")
    if regime != "risk_on":
        reasons.append("regime")
    value = row.get("valuation_margin")
    if value is not None and float(value) < 0:
        reasons.append("price>=fair_value")
    row["passed"] = not reasons
    row["reasons"] = reasons
    return row


def universe_as_of(as_of: date, limit: int = 300) -> list[dict[str, Any]]:
    """Universo líquido point-in-time, ordenado por ADV y puntuado."""
    raw = list(
        DailyPrice.objects.filter(
            trade_date__range=(as_of - timedelta(days=45), as_of),
            close__gt=0,
            volume__gt=0,
        )
        .values("company_id")
        .annotate(adv=Avg(F("close") * F("volume")), n=Count("id"))
        .filter(n__gte=15, adv__gte=V2_MIN_ADV)
        .order_by("-adv")[:limit]
    )
    companies = Company.objects.in_bulk([item["company_id"] for item in raw])
    regime = spy_regime(as_of)
    rows: list[dict[str, Any]] = []
    for item in raw:
        company = companies.get(item["company_id"])
        if company is None:
            continue
        row = factor_row(company, as_of, adv=float(item["adv"]))
        if row is None:
            continue
        rows.append(row)
    score_rows(rows)
    for row in rows:
        gate_row(row, regime)
        company = companies.get(row["company_id"])
        if company is not None and earnings_blackout(company, as_of):
            row["passed"] = False
            row["reasons"] = [*row["reasons"], "earnings_blackout"]
    return rows


def evaluate_entry_v2(
    company: Company, as_of: date, rows: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Evalúa una empresa contra el universo del día (para el hook vivo)."""
    rows = [dict(item) for item in rows] if rows is not None else universe_as_of(as_of)
    row = next((item for item in rows if item["company_id"] == company.id), None)
    if row is None:
        row = factor_row(company, as_of)
        if row is None:
            return {"passed": False, "score": None, "reasons": ["sin_datos"], "snapshot": {}}
        rows.append(row)
        score_rows(rows)
        gate_row(row, spy_regime(as_of))
    if float(row.get("score") or 0) < V2_SCORE_MIN and "score" not in row["reasons"]:
        row["passed"] = False
        row["reasons"] = [*row["reasons"], "score"]
    if earnings_blackout(company, as_of) and "earnings_blackout" not in row["reasons"]:
        row["passed"] = False
        row["reasons"] = [*row["reasons"], "earnings_blackout"]
    return {
        "passed": bool(row["passed"]),
        "score": row.get("score"),
        "reasons": list(row.get("reasons") or []),
        "snapshot": row,
    }


def sector_allows(
    sector: str | None,
    sector_value: float,
    equity: float,
    new_value: float,
    cap_pct: float = 25.0,
) -> bool:
    """Cap sectorial solo para sectores conocidos; 'Unknown' no bloquea."""
    if not sector or sector == "Unknown" or equity <= 0:
        return True
    return sector_value + new_value <= equity * cap_pct / 100


def size_v2(
    *,
    equity: float,
    cash: float,
    entry: float,
    stop: float,
    gross_exposure: float,
    open_positions: int,
    max_positions: int = V2_MAX_POSITIONS,
) -> int:
    """Shares por riesgo 0,5%, cap 10% por posición, gross 50% y slots."""
    risk = entry - stop
    if risk <= 0 or equity <= 0 or entry <= 0 or open_positions >= max_positions:
        return 0
    shares = int((equity * V2_RISK_PCT / 100) // risk)
    shares = min(shares, int((equity * V2_MAX_POSITION_PCT / 100) // entry))
    shares = min(shares, int(cash // entry))
    room = equity * V2_MAX_GROSS_PCT / 100 - gross_exposure
    if room <= 0:
        return 0
    shares = min(shares, int(room // entry))
    return max(shares, 0)


def _empty_result() -> dict[str, Any]:
    return {
        "status": "NO_ENTRY",
        "entry_date": None,
        "entry_price": None,
        "shares": 0,
        "stop_price": None,
        "tp_price": None,
        "trail_after": None,
        "exit_date": None,
        "exit_price": None,
        "exit_kind": None,
        "pnl_pct": None,
        "mfe_pct": None,
        "mae_pct": None,
        "days_held": 0,
    }


def simulate_trade(
    *,
    bars: list[dict[str, Any]],
    signal_date: date,
    entry_after: date | None = None,
    atr: float,
    equity: float | None = None,
    risk_pct: float = V2_RISK_PCT,
    max_position_pct: float = V2_MAX_POSITION_PCT,
    slippage: float = V2_SLIPPAGE,
    atr_multiple: float = V2_ATR_MULTIPLE,
    tp_rr: float = V2_RR,
    time_stop: int = V2_TIME_STOP,
    notional: float = V2_NOTIONAL,
    fair_value: float | None = None,
) -> dict[str, Any]:
    """Entrada al open siguiente, SL antes que TP, trailing tras +1R y time stop."""
    cutoff = entry_after or signal_date
    entry_idx = next((i for i, bar in enumerate(bars) if bar["date"] > cutoff), None)
    if entry_idx is None:
        return _empty_result()
    entry_bar = bars[entry_idx]
    entry_raw = entry_bar.get("open") or entry_bar.get("close")
    if not entry_raw or not atr or atr <= 0:
        return _empty_result()
    entry = float(entry_raw) * (1 + slippage)
    risk = atr_multiple * float(atr)
    stop = entry - risk
    tp = entry + tp_rr * risk
    fair_value = fair_value_for_bar(fair_value, entry_bar)
    if fair_value is not None:
        if fair_value <= entry:
            return _empty_result()
        tp = min(tp, float(fair_value))
    trail_after = entry + risk
    if stop <= 0:
        return _empty_result()
    if equity is None:
        shares = notional / entry
    else:
        shares = min(
            (float(equity) * risk_pct / 100) / risk,
            (float(equity) * max_position_pct / 100) / entry,
        )
    if shares <= 0:
        return _empty_result()

    mfe = -math.inf
    mae = math.inf
    for offset, bar in enumerate(bars[entry_idx:]):
        high = float(bar.get("high") or bar.get("close") or entry)
        low = float(bar.get("low") or bar.get("close") or entry)
        close = float(bar.get("close") or entry)
        mfe = max(mfe, (high / entry - 1) * 100)
        mae = min(mae, (low / entry - 1) * 100)
        days = offset + 1
        exit_price: float | None = None
        exit_kind: str | None = None
        open_price = float(bar.get("open") or close)
        if open_price <= stop:
            exit_price, exit_kind = open_price * (1 - slippage), "SL"
        elif low <= stop:
            exit_price, exit_kind = stop * (1 - slippage), "SL"
        elif high >= tp:
            exit_price, exit_kind = tp * (1 - slippage), "TP"
        elif days >= time_stop:
            exit_price, exit_kind = close * (1 - slippage), "TIME"
        if exit_price is not None:
            return {
                "status": "CLOSED",
                "entry_date": bars[entry_idx]["date"],
                "entry_price": entry,
                "shares": shares,
                "stop_price": stop,
                "tp_price": tp,
                "trail_after": trail_after,
                "exit_date": bar["date"],
                "exit_price": exit_price,
                "exit_kind": exit_kind,
                "pnl_pct": (exit_price / entry - 1) * 100,
                "mfe_pct": mfe,
                "mae_pct": mae,
                "days_held": days,
            }
        if high >= trail_after:
            stop = max(stop, entry, high - atr_multiple * float(atr))

    last = bars[-1]
    close = float(last.get("close") or entry)
    return {
        "status": "OPEN",
        "entry_date": bars[entry_idx]["date"],
        "entry_price": entry,
        "shares": shares,
        "stop_price": stop,
        "tp_price": tp,
        "trail_after": trail_after,
        "exit_date": None,
        "exit_price": None,
        "exit_kind": None,
        "pnl_pct": (close / entry - 1) * 100,
        "mfe_pct": mfe,
        "mae_pct": mae,
        "days_held": len(bars) - entry_idx,
    }
