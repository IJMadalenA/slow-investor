"""Diagnóstico H4 (etapa 07): muro de valoración y geometría del riesgo.

Solo lectura: no opera, no escribe, no llama al broker.

4A mide qué habría pasado si el filtro de valoración no hubiera abortado:
retorno, MFE/MAE y la esperanza matemática hipotética con la geometría base
del sistema (SL 2xATR, TP 1.5R). 4B proyecta rejillas TP/SL sobre los fills
reales para buscar una geometría viable, con filtro de ruina psicológica.

Las consultas a DailyPrice se agrupan por ticker y se cargan completas en
memoria: nunca una query por vela ni por blueprint.
"""

from __future__ import annotations

import bisect
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from django.utils import timezone

from apps.core.models import SystemEvent
from apps.market.models import DailyPrice
from apps.tactics.models import TradeBlueprint
from apps.tactics.services.atr import atr
from apps.tactics.services.execution_metrics import abort_cause

ATR_PERIOD = 14
ABORT_WINDOW = 30
HOLD_SESSIONS = 60
RISK_ATR_MULTIPLE = 2.0
BASE_RR = 1.5
HAIRCUT_R = 0.15
MIN_TRADES = 20
MIN_WIN_RATE = 20.0
MAX_CONSECUTIVE_LOSSES = 10

Bar = tuple[date, float, float, float]  # trade_date, high, low, close

ATR_GRID: tuple[tuple[float, float], ...] = tuple(
    (sl, rr) for sl in (1.0, 1.5, 2.0, 2.5, 3.0) for rr in (0.5, 1.0, 1.5, 2.0, 3.0)
)
PCT_GRID: tuple[tuple[float, float], ...] = tuple(
    (sl, tp)
    for sl in (5.0, 7.5, 10.0, 12.5, 15.0, 20.0)
    for tp in (5.0, 7.5, 10.0, 12.5, 15.0, 20.0)
)


@dataclass(frozen=True)
class Trade:
    entry_date: date
    entry: float
    atr_value: float
    future: tuple[Bar, ...]


def build_report(days: int = 90) -> dict[str, Any]:
    """Informe H4 completo: 4A (abortos) + 4B (geometría)."""
    end = timezone.localdate()
    start = end - timedelta(days=days)
    frames = _load_frames(start, end)
    return {
        "period": {"start": str(start), "end": str(end), "days": days},
        "aborts": build_aborts(start, frames),
        "geometry": build_geometry(start, frames),
    }


# --- carga batcheada --------------------------------------------------------


def _load_frames(start: date, end: date) -> dict[Any, list[Bar]]:
    """Una sola query: velas completas por ticker, en orden ascendente."""
    rows = (
        DailyPrice.objects.filter(
            trade_date__gte=start - timedelta(days=ATR_PERIOD * 3),
            trade_date__lte=end,
            high__isnull=False,
            low__isnull=False,
            close__isnull=False,
        )
        .exclude(close=0)
        .order_by("company_id", "trade_date")
        .values_list("company_id", "trade_date", "high", "low", "close")
    )
    frames: dict[Any, list[Bar]] = defaultdict(list)
    for company_id, trade_date, high, low, close in rows:
        frames[company_id].append((trade_date, float(high), float(low), float(close)))
    return dict(frames)


def _anchor_index(frame: list[Bar], when: date) -> int | None:
    """Última vela con trade_date <= when (búsqueda binaria)."""
    if not frame or frame[0][0] > when:
        return None
    dates = [bar[0] for bar in frame]
    idx = bisect.bisect_right(dates, when) - 1
    return idx if idx >= 0 else None


def _atr_at(frame: list[Bar], idx: int) -> float | None:
    seed = frame[max(0, idx - ATR_PERIOD) : idx + 1]
    rows = [{"high": high, "low": low, "close": close} for _, high, low, close in seed]
    value = atr(rows, ATR_PERIOD)
    return value if value and value > 0 else None


def _simulate(future: tuple[Bar, ...], entry: float, sl: float, tp: float) -> tuple[float, str]:
    """Primer toque. Si SL y TP caen en la misma vela, gana el SL (conservador)."""
    for _, high, low, _close in future:
        if low <= sl:
            return sl, "SL"
        if high >= tp:
            return tp, "TP"
    if not future:
        return entry, "TIME"
    return future[-1][3], "TIME"


def _stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "median": None, "mean": None}
    return {
        "n": len(values),
        "median": round(statistics.median(values), 4),
        "mean": round(statistics.fmean(values), 4),
    }


def _pct(part: int, total: int) -> float | None:
    return round(part / total * 100, 2) if total else None


# --- 4A: cohorte de abortos -------------------------------------------------


def build_aborts(start: date, frames: dict[Any, list[Bar]] | None = None) -> dict[str, Any]:
    if frames is None:
        frames = _load_frames(start, timezone.localdate())

    events = [
        event
        for event in SystemEvent.objects.filter(
            kind=SystemEvent.Kind.TACTICS,
            created_at__date__gte=start,
            dedup_key__contains=":ABORT:",
        )
        .select_related("company")
        .order_by("created_at")
        if abort_cause(event.message) == "valoracion"
    ]

    sin_company = sum(1 for event in events if event.company is None)
    anchor_returns: dict[int, list[float]] = {15: [], 30: []}
    mfe: list[float] = []
    mae: list[float] = []
    full_mfe: list[float] = []
    full_mae: list[float] = []
    full_ret30: list[float] = []
    hyp_r: list[float] = []
    hyp_kinds: list[str] = []
    sin_precio = sin_atr = 0

    for event in events:
        if event.company is None:
            continue
        frame = frames.get(event.company.pk) or []
        idx = _anchor_index(frame, event.created_at.date())
        if idx is None:
            sin_precio += 1
            continue
        anchor_close = frame[idx][3]
        atr_value = _atr_at(frame, idx)
        if atr_value is None:
            sin_atr += 1
            continue
        future = tuple(frame[idx + 1 : idx + 1 + ABORT_WINDOW])
        if not future:
            sin_precio += 1
            continue
        for horizon in anchor_returns:
            if len(future) >= horizon:
                anchor_returns[horizon].append((future[horizon - 1][3] / anchor_close - 1) * 100)
        mfe.append((max(bar[1] for bar in future) / anchor_close - 1) * 100)
        mae.append((min(bar[2] for bar in future) / anchor_close - 1) * 100)
        if len(future) >= ABORT_WINDOW:
            full_mfe.append((max(bar[1] for bar in future) / anchor_close - 1) * 100)
            full_mae.append((min(bar[2] for bar in future) / anchor_close - 1) * 100)
            full_ret30.append((future[ABORT_WINDOW - 1][3] / anchor_close - 1) * 100)

        stop = atr_value * RISK_ATR_MULTIPLE
        exit_price, kind = _simulate(
            future, anchor_close, anchor_close - stop, anchor_close + stop * BASE_RR
        )
        hyp_r.append((exit_price - anchor_close) / stop)
        hyp_kinds.append(kind)

    total_r = round(sum(hyp_r), 4)
    return {
        "status": "OK" if hyp_r else "SIN_DATOS",
        "n": len(events),
        "sin_company": sin_company,
        "sin_precio": sin_precio,
        "sin_atr": sin_atr,
        "evaluated": len(hyp_r),
        "ret_15": _stats(anchor_returns[15]),
        "ret_30": _stats(anchor_returns[30]),
        "mfe_30": _stats(mfe),
        "mae_30": _stats(mae),
        "touch_plus_10_pct": _pct(sum(1 for value in mfe if value >= 10.0), len(mfe)),
        "window_lt_30": len(hyp_r) - len(full_ret30),
        "full_window": {
            "n": len(full_ret30),
            "ret_30": _stats(full_ret30),
            "mfe_30": _stats(full_mfe),
            "mae_30": _stats(full_mae),
        },
        "hypothetical": {
            "geometry": "SL 2.0xATR · TP 1.5R",
            "expectancy_r": _stats(hyp_r)["mean"],
            "total_r": total_r if hyp_r else None,
            "win_rate_pct": _pct(hyp_kinds.count("TP"), len(hyp_kinds)),
            "pct_time_stop": _pct(hyp_kinds.count("TIME"), len(hyp_kinds)),
            "total_pct_equity_at_1pct_risk": total_r if hyp_r else None,
        },
        "control": _operated_control(start, frames),
        "lower_bound": True,
    }


def _operated_control(start: date, frames: dict[Any, list[Bar]]) -> dict[str, Any]:
    """Misma ventana forward para la cohorte que sí operó."""
    returns: dict[int, list[float]] = {15: [], 30: []}
    mfe: list[float] = []
    mae: list[float] = []
    actual_r: list[float] = []

    blueprints = (
        TradeBlueprint.objects.filter(
            created_at__date__gte=start,
            broker_filled_avg_price__isnull=False,
        )
        .select_related("outcome__verdict")
        .order_by("created_at")
    )
    for blueprint in blueprints:
        company_id = blueprint.outcome.verdict.company_id
        frame = frames.get(company_id) or []
        filled_at = blueprint.submitted_at or blueprint.created_at
        idx = _anchor_index(frame, filled_at.date())
        if idx is None:
            continue
        entry = float(blueprint.broker_filled_avg_price or 0)
        if entry <= 0:
            continue
        future = tuple(frame[idx + 1 : idx + 1 + ABORT_WINDOW])
        if not future:
            continue
        for horizon in returns:
            if len(future) >= horizon:
                returns[horizon].append((future[horizon - 1][3] / entry - 1) * 100)
        mfe.append((max(bar[1] for bar in future) / entry - 1) * 100)
        mae.append((min(bar[2] for bar in future) / entry - 1) * 100)
        if blueprint.exit_price is not None and blueprint.stop_distance:
            actual_r.append((float(blueprint.exit_price) - entry) / float(blueprint.stop_distance))

    return {
        "n": len(actual_r),
        "ret_15": _stats(returns[15]),
        "ret_30": _stats(returns[30]),
        "mfe_30": _stats(mfe),
        "mae_30": _stats(mae),
        "actual_expectancy_r": _stats(actual_r)["mean"],
    }


# --- 4B: rejilla de geometría -----------------------------------------------


def build_geometry(start: date, frames: dict[Any, list[Bar]] | None = None) -> dict[str, Any]:
    if frames is None:
        frames = _load_frames(start, timezone.localdate())

    blueprints = (
        TradeBlueprint.objects.filter(
            created_at__date__gte=start,
            broker_filled_avg_price__isnull=False,
            atr_value__gt=0,
        )
        .select_related("outcome__verdict")
        .order_by("created_at")
    )

    trades: list[Trade] = []
    skipped = 0
    for blueprint in blueprints:
        company_id = blueprint.outcome.verdict.company_id
        frame = frames.get(company_id) or []
        filled_at = blueprint.submitted_at or blueprint.created_at
        idx = _anchor_index(frame, filled_at.date())
        if idx is None or idx + 1 >= len(frame):
            skipped += 1
            continue
        entry = float(blueprint.broker_filled_avg_price or 0)
        atr_value = float(blueprint.atr_value or 0)
        if entry <= 0 or atr_value <= 0:
            skipped += 1
            continue
        # La vela de entrada se excluye: el fill ocurre dentro de ella y usarla
        # permitiría un toque con información que el sistema no tenía al decidir.
        future = tuple(frame[idx + 1 : idx + 1 + HOLD_SESSIONS])
        trades.append(
            Trade(entry_date=filled_at.date(), entry=entry, atr_value=atr_value, future=future)
        )

    atr_cells = [_cell(trades, sl, rr, start, kind="atr") for sl, rr in ATR_GRID]
    pct_cells = [_cell(trades, sl, tp, start, kind="pct") for sl, tp in PCT_GRID]
    return {
        "status": "OK" if trades else "SIN_DATOS",
        "n_trades": len(trades),
        "skipped": skipped,
        "control": _sanity_control(start, atr_cells),
        "atr_grid": [_row(cell) for cell in atr_cells],
        "pct_grid": [_row(cell) for cell in pct_cells],
        "candidates": _candidates(atr_cells + pct_cells),
        "in_sample": True,
    }


def _cell(
    trades: list[Trade], first: float, second: float, start: date, *, kind: str
) -> dict[str, Any]:
    """Una celda de la rejilla. kind='atr': (SL xATR, RR); 'pct': (SL %, TP %)."""
    results: list[tuple[date, float]] = []
    kinds: list[str] = []
    for trade in trades:
        if kind == "atr":
            stop = trade.atr_value * first
            sl = trade.entry - stop
            tp = trade.entry + stop * second
        else:
            sl = trade.entry * (1 - first / 100)
            tp = trade.entry * (1 + second / 100)
            stop = trade.entry - sl
        if stop <= 0:
            continue
        exit_price, exit_kind = _simulate(trade.future, trade.entry, sl, tp)
        results.append((trade.entry_date, (exit_price - trade.entry) / stop))
        kinds.append(exit_kind)

    if not results:
        return {
            "kind": kind,
            "first": first,
            "second": second,
            "n": 0,
            "win_rate_pct": None,
            "expectancy_r": None,
            "expectancy_net_r": None,
            "median_r": None,
            "total_r": None,
            "max_consecutive_losses": 0,
            "pct_time_stop": None,
            "oos_ok": False,
            "viable": False,
        }

    results.sort(key=lambda item: item[0])
    pnl = [value for _, value in results]
    cutoff = timezone.localdate() - timedelta(days=30)
    early = [value for day, value in results if day < cutoff]
    late = [value for day, value in results if day >= cutoff]
    early_mean = statistics.fmean(early) if early else None
    late_mean = statistics.fmean(late) if late else None
    oos_ok = early_mean is not None and late_mean is not None and early_mean > 0 and late_mean > 0
    win_rate = _pct(sum(1 for value in pnl if value > 0), len(pnl)) or 0.0
    expectancy = statistics.fmean(pnl)
    expectancy_net = expectancy - HAIRCUT_R
    max_losses = _max_consecutive_losses(pnl)
    viable = (
        len(pnl) >= MIN_TRADES
        and win_rate >= MIN_WIN_RATE
        and max_losses <= MAX_CONSECUTIVE_LOSSES
        and expectancy_net > 0
        and oos_ok
    )
    return {
        "kind": kind,
        "first": first,
        "second": second,
        "n": len(pnl),
        "win_rate_pct": win_rate,
        "expectancy_r": round(expectancy, 4),
        "expectancy_net_r": round(expectancy_net, 4),
        "median_r": round(statistics.median(pnl), 4),
        "total_r": round(sum(pnl), 4),
        "max_consecutive_losses": max_losses,
        "pct_time_stop": _pct(kinds.count("TIME"), len(kinds)),
        "oos_ok": oos_ok,
        "viable": viable,
    }


def _max_consecutive_losses(pnl: list[float]) -> int:
    current = longest = 0
    for value in pnl:
        if value <= 0:
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return longest


def _sanity_control(start: date, cells: list[dict[str, Any]]) -> dict[str, Any]:
    control = next(
        (
            cell
            for cell in cells
            if cell["kind"] == "atr" and cell["first"] == 2.0 and cell["second"] == 1.5
        ),
        None,
    )
    rows = TradeBlueprint.objects.filter(
        created_at__date__gte=start,
        exit_price__isnull=False,
        broker_filled_avg_price__isnull=False,
        stop_distance__gt=0,
    ).values_list("exit_price", "broker_filled_avg_price", "stop_distance")
    real = [(float(exit_price) - float(fill)) / float(stop) for exit_price, fill, stop in rows]
    real_mean = round(statistics.fmean(real), 4) if real else None
    sim_mean = control["expectancy_r"] if control else None
    delta = (
        round(sim_mean - real_mean, 4) if sim_mean is not None and real_mean is not None else None
    )
    return {
        "geometry": "SL 2.0xATR · TP 1.5R",
        "n": len(real),
        "real_mean_r": real_mean,
        "sim_mean_r": sim_mean,
        "delta": delta,
        "ok": delta is not None and abs(delta) <= 0.3,
    }


def _candidates(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    viable = [cell for cell in cells if cell["viable"]]
    viable.sort(key=lambda cell: cell["expectancy_net_r"] or 0, reverse=True)
    return [
        {
            "kind": cell["kind"],
            "first": cell["first"],
            "second": cell["second"],
            "n": cell["n"],
            "win_rate_pct": cell["win_rate_pct"],
            "expectancy_net_r": cell["expectancy_net_r"],
            "max_consecutive_losses": cell["max_consecutive_losses"],
        }
        for cell in viable[:5]
    ]


def _row(cell: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": cell["kind"],
        "first": cell["first"],
        "second": cell["second"],
        "n": cell["n"],
        "win_rate_pct": cell["win_rate_pct"],
        "expectancy_r": cell["expectancy_r"],
        "expectancy_net_r": cell["expectancy_net_r"],
        "median_r": cell["median_r"],
        "total_r": cell["total_r"],
        "max_consecutive_losses": cell["max_consecutive_losses"],
        "pct_time_stop": cell["pct_time_stop"],
        "oos_ok": cell["oos_ok"],
        "viable": cell["viable"],
    }


# --- formato ----------------------------------------------------------------


def format_report(report: dict[str, Any]) -> str:
    period = report["period"]
    aborts = report["aborts"]
    geometry = report["geometry"]
    lines = [
        f"# Diagnóstico H4 — {period['start']} → {period['end']}",
        "",
        "## 4A · Muro de valoración",
        "",
        f"- Abortos por valoración: {aborts['n']} "
        f"(sin company {aborts['sin_company']}, sin precio {aborts['sin_precio']}, "
        f"sin ATR {aborts['sin_atr']}, evaluados {aborts['evaluated']})",
        f"- ret 15d: mediana {_fmt_pct(aborts['ret_15']['median'])} · "
        f"ret 30d: mediana {_fmt_pct(aborts['ret_30']['median'])}",
        f"- MFE 30d: {_fmt_pct(aborts['mfe_30']['median'])} · "
        f"MAE 30d: {_fmt_pct(aborts['mae_30']['median'])} · "
        f"tocó +10%: {_fmt_pct(aborts['touch_plus_10_pct'])}",
        f"- Ventana completa (30 sesiones): n {aborts['full_window']['n']} · "
        f"ret 30d {_fmt_pct(aborts['full_window']['ret_30']['median'])} · "
        f"MFE {_fmt_pct(aborts['full_window']['mfe_30']['median'])} · "
        f"MAE {_fmt_pct(aborts['full_window']['mae_30']['median'])} · "
        f"ventanas cortas {aborts['window_lt_30']}",
        f"- Hipotético (SL 2xATR, TP 1.5R): expectancy "
        f"{_fmt_r(aborts['hypothetical']['expectancy_r'])} · "
        f"total {_fmt_r(aborts['hypothetical']['total_r'])} · "
        f"acierto {_fmt_pct(aborts['hypothetical']['win_rate_pct'])} · "
        f"time-stop {_fmt_pct(aborts['hypothetical']['pct_time_stop'])}",
        f"- Control operado: n {aborts['control']['n']} · "
        f"ret 30d {_fmt_pct(aborts['control']['ret_30']['median'])} · "
        f"expectancy real {_fmt_r(aborts['control']['actual_expectancy_r'])}",
        "",
        "## 4B · Geometría del riesgo",
        "",
        f"- Trades simulados: {geometry['n_trades']} · omitidos {geometry['skipped']}",
        f"- Control de sanidad: real {_fmt_r(geometry['control']['real_mean_r'])} vs "
        f"simulado {_fmt_r(geometry['control']['sim_mean_r'])} · "
        f"delta {_fmt_r(geometry['control']['delta'])} · "
        f"{'OK' if geometry['control']['ok'] else 'REVISAR'}",
        "",
        "### Candidatas (n≥20, acierto≥20%, racha≤10, expectancy neta>0, OOS>0)",
        "",
    ]
    if not geometry["candidates"]:
        lines.append("Ninguna celda cumple los cinco filtros.")
    lines.extend(_grid_table(geometry["atr_grid"], "ATR"))
    lines.extend(_grid_table(geometry["pct_grid"], "porcentual"))
    for cell in geometry["candidates"]:
        label = (
            f"SL {cell['first']}xATR / TP {cell['second']}R"
            if cell["kind"] == "atr"
            else f"SL {cell['first']}% / TP {cell['second']}%"
        )
        lines.append(
            f"- {label}: n {cell['n']} · acierto {_fmt_pct(cell['win_rate_pct'])} · "
            f"expectancy neta {_fmt_r(cell['expectancy_net_r'])} · "
            f"racha {cell['max_consecutive_losses']}"
        )
    lines.extend(
        [
            "",
            "> Rejilla in-sample. Ninguna celda se promueve sin validación paper de 30 días.",
            "",
        ]
    )
    return "\n".join(lines)


def _grid_table(cells: list[dict[str, Any]], label: str) -> list[str]:
    header = (
        f"\n### Rejilla {label}\n\n"
        "| SL | TP | n | acierto | exp R | exp neta R | racha | time-stop | OOS | viable |\n"
        "|----|----|---|---------|-------|------------|-------|-----------|-----|--------|"
    )
    lines = [header]
    for cell in cells:
        if cell["kind"] == "atr":
            sl, tp = f"{cell['first']}xATR", f"{cell['second']}R"
        else:
            sl, tp = f"{cell['first']}%", f"{cell['second']}%"
        lines.append(
            f"| {sl} | {tp} | {cell['n']} | {_fmt_pct(cell['win_rate_pct'])} | "
            f"{_fmt_r(cell['expectancy_r'])} | {_fmt_r(cell['expectancy_net_r'])} | "
            f"{cell['max_consecutive_losses']} | {_fmt_pct(cell['pct_time_stop'])} | "
            f"{'sí' if cell['oos_ok'] else 'no'} | {'sí' if cell['viable'] else 'no'} |"
        )
    lines.append("")
    return lines


def _fmt_pct(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2f}%"


def _fmt_r(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2f}R"
