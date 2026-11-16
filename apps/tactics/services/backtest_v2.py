"""Backtest walk-forward v2: panel mensual, cartera y métricas."""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from apps.market.models import DailyPrice
from apps.supply_chain.services.alpha import spy_return
from apps.tactics.services.atr import atr
from apps.tactics.services.strategy_v2 import (
    V2_ATR_MULTIPLE,
    V2_MAX_POSITIONS,
    V2_SLIPPAGE,
    V2_TIME_STOP,
    adjusted_bar,
    fair_value_for_bar,
    sector_allows,
    size_v2,
    universe_as_of,
)


def monthly_dates(start: date, end: date) -> list[date]:
    """Primera sesión SPY de cada mes dentro del rango."""
    dates = list(
        DailyPrice.objects.filter(company__ticker="SPY", trade_date__gte=start, trade_date__lte=end)
        .order_by("trade_date")
        .values_list("trade_date", flat=True)
    )
    seen: set[tuple[int, int]] = set()
    out: list[date] = []
    for item in dates:
        key = (item.year, item.month)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def build_panel(dates: list[date], limit: int = 300) -> dict[date, list[dict[str, Any]]]:
    return {day: universe_as_of(day, limit=limit) for day in dates}


def _load_bars(
    company_ids: set[int], start: date, end: date
) -> dict[int, dict[date, dict[str, Any]]]:
    out: dict[int, dict[date, dict[str, Any]]] = defaultdict(dict)
    rows = DailyPrice.objects.filter(
        company_id__in=company_ids,
        trade_date__gte=start,
        trade_date__lte=end,
        close__gt=0,
    ).values("company_id", "trade_date", "open", "high", "low", "close", "adj_close")
    for row in rows:
        out[row["company_id"]][row["trade_date"]] = adjusted_bar(row)
    return out


def _atr_at(
    bars: dict[date, dict[str, Any]], as_of: date, cache: dict[tuple[int, date], float | None]
) -> float | None:
    key = (id(bars), as_of)
    if key in cache:
        return cache[key]
    rows = [
        bar
        for day, bar in sorted(bars.items())
        if day <= as_of and bar.get("high") is not None and bar.get("low") is not None
    ][-15:]
    cache[key] = atr(rows, 14)
    return cache[key]


def metrics(
    trades: list[dict[str, Any]],
    equity_curve: list[tuple[date, float]],
    initial: float,
    final: float,
    spy_total_pct: float | None = None,
) -> dict[str, Any]:
    total = (final / initial - 1) * 100 if initial > 0 else 0.0
    peak = initial
    max_dd = 0.0
    for _day, equity in equity_curve:
        peak = max(peak, equity)
        if peak > 0:
            max_dd = min(max_dd, (equity / peak - 1) * 100)
    wins = [t["pnl_pct"] for t in trades if (t.get("pnl_pct") or 0) > 0]

    def cash_pnl(trade: dict[str, Any]) -> float:
        try:
            return (float(trade["exit_price"]) - float(trade["entry_price"])) * float(
                trade["shares"]
            )
        except (KeyError, TypeError, ValueError):
            return float(trade.get("pnl_pct") or 0.0)

    gross_win = sum(max(cash_pnl(t), 0.0) for t in trades)
    gross_loss = abs(sum(min(cash_pnl(t), 0.0) for t in trades))
    alphas = [t["alpha_pct"] for t in trades if t.get("alpha_pct") is not None]
    years = 0.0
    if len(equity_curve) > 1:
        years = max((equity_curve[-1][0] - equity_curve[0][0]).days / 365.25, 1 / 365.25)
    cagr = ((final / initial) ** (1 / years) - 1) * 100 if initial > 0 and years > 0 else None
    return {
        "total_return_pct": round(total, 2),
        "cagr_pct": round(cagr, 2) if cagr is not None else None,
        "max_drawdown_pct": round(max_dd, 2),
        "alpha_vs_spy_pct": (
            round(total - spy_total_pct, 2) if spy_total_pct is not None else None
        ),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 1) if trades else 0.0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        "n_trades": len(trades),
        "avg_trade_alpha_pct": round(statistics.mean(alphas), 2) if alphas else None,
        "median_trade_alpha_pct": round(statistics.median(alphas), 2) if alphas else None,
    }


def run_period(
    panel: dict[date, list[dict[str, Any]]],
    start: date,
    end: date,
    score_min: float,
    *,
    initial: float = 100_000.0,
) -> dict[str, Any]:
    """Cartera long-only con entradas al open siguiente y salidas v2."""
    if not panel:
        return {"metrics": metrics([], [], initial, initial), "trades": []}
    company_ids = {row["company_id"] for rows in panel.values() for row in rows}
    bars = _load_bars(company_ids, start - timedelta(days=30), end)
    sessions = list(
        DailyPrice.objects.filter(company__ticker="SPY", trade_date__gte=start, trade_date__lte=end)
        .order_by("trade_date")
        .values_list("trade_date", flat=True)
    )
    if not sessions:
        return {"metrics": metrics([], [], initial, initial), "trades": []}
    spy_bars = {
        row["trade_date"]: row
        for row in DailyPrice.objects.filter(
            company__ticker="SPY", trade_date__gte=start, trade_date__lte=end
        ).values("trade_date", "close", "adj_close")
    }
    cash = initial
    positions: dict[int, dict[str, Any]] = {}
    pending: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    curve: list[tuple[date, float]] = []
    atr_cache: dict[tuple[int, date], float | None] = {}
    last_close: dict[int, float] = {}

    def spy_close(day: date) -> float | None:
        bar = spy_bars.get(day)
        if not bar:
            return None
        return float(bar["adj_close"] or bar["close"])

    for day in sessions:
        # Entradas pendientes: open de esta sesión.
        if pending:
            for row in pending:
                if len(positions) >= V2_MAX_POSITIONS:
                    break
                bar = bars.get(row["company_id"], {}).get(day)
                if not bar or not bar.get("open"):
                    continue
                entry = float(bar["open"]) * (1 + V2_SLIPPAGE)
                atr_value = _atr_at(bars[row["company_id"]], row["_signal_date"], atr_cache)
                if atr_value is None:
                    continue
                stop = entry - V2_ATR_MULTIPLE * atr_value
                if stop <= 0:
                    continue
                fair = fair_value_for_bar(row.get("fair_value"), bar)
                if fair is not None and float(fair) <= entry:
                    continue
                equity_now = cash + sum(
                    p["shares"] * last_close.get(cid, p["entry_price"])
                    for cid, p in positions.items()
                )
                shares = size_v2(
                    equity=equity_now,
                    cash=cash,
                    entry=entry,
                    stop=stop,
                    gross_exposure=sum(
                        p["shares"] * last_close.get(cid, p["entry_price"])
                        for cid, p in positions.items()
                    ),
                    open_positions=len(positions),
                )
                if shares <= 0:
                    continue
                sector = row.get("sector") or "Unknown"
                sector_value = sum(
                    p["shares"] * last_close.get(cid, p["entry_price"])
                    for cid, p in positions.items()
                    if p.get("sector") == sector
                )
                if not sector_allows(sector, sector_value, equity_now, shares * entry):
                    continue
                cash -= shares * entry
                positions[row["company_id"]] = {
                    "company_id": row["company_id"],
                    "ticker": row["ticker"],
                    "sector": sector,
                    "entry_date": day,
                    "entry_price": entry,
                    "shares": shares,
                    "stop": stop,
                    "tp": (
                        min(entry + 2 * (entry - stop), float(fair))
                        if fair
                        else entry + 2 * (entry - stop)
                    ),
                    "trail_after": entry + (entry - stop),
                    "atr": atr_value,
                    "days": 0,
                    "score": row["score"],
                }
            pending = []

        # Gestión de salidas.
        for cid, pos in list(positions.items()):
            bar = bars.get(cid, {}).get(day)
            if not bar:
                continue
            pos["days"] += 1
            high = float(bar.get("high") or bar.get("close") or pos["entry_price"])
            low = float(bar.get("low") or bar.get("close") or pos["entry_price"])
            close = float(bar.get("close") or pos["entry_price"])
            open_price = float(bar.get("open") or close)
            exit_price: float | None = None
            exit_kind: str | None = None
            if open_price <= pos["stop"]:
                exit_price, exit_kind = open_price * (1 - V2_SLIPPAGE), "SL"
            elif low <= pos["stop"]:
                exit_price, exit_kind = pos["stop"] * (1 - V2_SLIPPAGE), "SL"
            elif high >= pos["tp"]:
                exit_price, exit_kind = pos["tp"] * (1 - V2_SLIPPAGE), "TP"
            elif pos["days"] >= V2_TIME_STOP:
                exit_price, exit_kind = close * (1 - V2_SLIPPAGE), "TIME"
            if exit_price is None:
                if high >= pos["trail_after"]:
                    pos["stop"] = max(
                        pos["stop"], pos["entry_price"], high - V2_ATR_MULTIPLE * pos["atr"]
                    )
                continue
            cash += pos["shares"] * exit_price
            bench = spy_return(pos["entry_date"], day)
            pnl = (exit_price / pos["entry_price"] - 1) * 100
            trades.append(
                {
                    "ticker": pos["ticker"],
                    "sector": pos.get("sector"),
                    "entry_date": str(pos["entry_date"]),
                    "exit_date": str(day),
                    "entry_price": round(pos["entry_price"], 4),
                    "exit_price": round(exit_price, 4),
                    "shares": round(pos["shares"], 4),
                    "exit_kind": exit_kind,
                    "pnl_pct": round(pnl, 2),
                    "benchmark_pct": round(bench * 100, 2) if bench is not None else None,
                    "alpha_pct": round(pnl - bench * 100, 2) if bench is not None else None,
                    "days_held": pos["days"],
                    "score": pos["score"],
                }
            )
            del positions[cid]

        for cid in positions:
            bar = bars.get(cid, {}).get(day)
            if bar and bar.get("close"):
                last_close[cid] = float(bar["close"])
        equity = cash + sum(
            p["shares"] * float((bars.get(cid, {}).get(day) or {}).get("close") or p["entry_price"])
            for cid, p in positions.items()
        )
        curve.append((day, equity))

        if day in panel and len(positions) < V2_MAX_POSITIONS:
            candidates = [
                row
                for row in panel[day]
                if row.get("passed")
                and float(row.get("score") or 0) >= score_min
                and row["company_id"] not in positions
            ]
            candidates.sort(key=lambda row: row["score"], reverse=True)
            slots = V2_MAX_POSITIONS - len(positions)
            pending = [{**row, "_signal_date": day} for row in candidates[:slots]]

    # Cierre final de posiciones abiertas.
    last_day = sessions[-1]
    for cid, pos in list(positions.items()):
        bar = bars.get(cid, {}).get(last_day)
        close = float(last_close.get(cid) or (bar or {}).get("close") or pos["entry_price"]) * (
            1 - V2_SLIPPAGE
        )
        cash += pos["shares"] * close
        bench = spy_return(pos["entry_date"], last_day)
        pnl = (close / pos["entry_price"] - 1) * 100
        trades.append(
            {
                "ticker": pos["ticker"],
                "sector": pos.get("sector"),
                "entry_date": str(pos["entry_date"]),
                "exit_date": str(last_day),
                "entry_price": round(pos["entry_price"], 4),
                "exit_price": round(close, 4),
                "shares": round(pos["shares"], 4),
                "exit_kind": "TIME",
                "pnl_pct": round(pnl, 2),
                "benchmark_pct": round(bench * 100, 2) if bench is not None else None,
                "alpha_pct": round(pnl - bench * 100, 2) if bench is not None else None,
                "days_held": pos["days"],
                "score": pos["score"],
            }
        )
    final = cash
    first_spy = spy_close(sessions[0])
    last_spy = spy_close(sessions[-1])
    spy_total = (
        (last_spy / first_spy - 1) * 100 if first_spy and last_spy and first_spy > 0 else None
    )
    return {"metrics": metrics(trades, curve, initial, final, spy_total), "trades": trades}
