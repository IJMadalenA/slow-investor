"""Shadow ledger v2: señales reales, trades hipotéticos y alpha vs SPY."""

from __future__ import annotations

import math
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from apps.market.models import DailyPrice
from apps.market.services.sessions import signal_session
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services.alpha import spy_return, summarize
from apps.supply_chain.services.tribunal import BUY_LEVELS
from apps.tactics.models import ShadowTrade
from apps.tactics.services.atr import atr
from apps.tactics.services.strategy_v2 import (
    adjusted_bar,
    evaluate_entry_v2,
    simulate_trade,
    universe_as_of,
)


def _jsonable(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _bars(company_id: int, start: date, end: date | None = None) -> list[dict[str, Any]]:
    qs = DailyPrice.objects.filter(
        company_id=company_id,
        trade_date__gte=start - timedelta(days=60),
        close__gt=0,
    )
    if end is not None:
        qs = qs.filter(trade_date__lte=end)
    rows = qs.order_by("trade_date").values(
        "trade_date", "open", "high", "low", "close", "adj_close"
    )
    return [adjusted_bar(row) for row in rows]


def _atr_at(bars: list[dict[str, Any]], signal_date: date) -> float | None:
    rows = [
        {
            "date": row["trade_date"],
            "open": row["open"],
            "high": row["high"],
            "low": row["low"],
            "close": row["close"],
        }
        for row in bars
        if row["trade_date"] <= signal_date
    ][-15:]
    return atr(rows, 14)


def _decorate(shadow: ShadowTrade, result: dict[str, Any], last_date: date) -> None:
    bench = (
        spy_return(result["entry_date"], result["exit_date"] or last_date)
        if result.get("entry_date")
        else None
    )
    shadow.status = (
        ShadowTrade.Status.CLOSED if result["status"] == "CLOSED" else ShadowTrade.Status.OPEN
    )
    # La base ajustada puede cambiar por dividendos: mantener coherentes los
    # campos absolutos con el pnl recalculado, no solo el porcentaje.
    shadow.entry_date = result.get("entry_date") or shadow.entry_date
    shadow.entry_price = Decimal(str(round(float(result["entry_price"]), 4)))
    shadow.shares = Decimal(str(round(float(result["shares"]), 4)))
    shadow.notional = Decimal(str(round(float(result["shares"]) * float(result["entry_price"]), 2)))
    shadow.stop_price = Decimal(str(round(float(result["stop_price"]), 4)))
    shadow.tp_price = Decimal(str(round(float(result["tp_price"]), 4)))
    shadow.trail_after = Decimal(str(round(float(result["trail_after"]), 4)))
    shadow.exit_date = result.get("exit_date")
    shadow.exit_price = (
        Decimal(str(round(result["exit_price"], 4))) if result.get("exit_price") else None
    )
    shadow.exit_kind = result.get("exit_kind")
    shadow.pnl_pct = round(result["pnl_pct"], 2) if result.get("pnl_pct") is not None else None
    shadow.benchmark_return_pct = round(bench * 100, 2) if bench is not None else None
    shadow.alpha_pct = (
        round(shadow.pnl_pct - shadow.benchmark_return_pct, 2)
        if shadow.pnl_pct is not None and shadow.benchmark_return_pct is not None
        else None
    )
    shadow.mfe_pct = round(result["mfe_pct"], 2) if result.get("mfe_pct") is not None else None
    shadow.mae_pct = round(result["mae_pct"], 2) if result.get("mae_pct") is not None else None
    shadow.days_held = result.get("days_held") or None


def create_retro_shadows(
    start: date, end: date, *, gate: bool = True, limit: int | None = None
) -> int:
    """Crea shadows para veredictos BUY históricos; devuelve cuántos creó."""
    qs = (
        TribunalVerdict.objects.filter(
            verdict__in=BUY_LEVELS,
            created_at__date__gte=start,
            created_at__date__lte=end,
        )
        .exclude(source__startswith="experiment:")
        .select_related("company")
        .order_by("created_at")
    )
    if limit:
        qs = qs[:limit]
    existing = set(
        ShadowTrade.objects.filter(strategy_version="v2", mode=ShadowTrade.Mode.RETRO).values_list(
            "verdict_id", flat=True
        )
    )
    created = 0
    universe_cache: dict[date, list[dict[str, Any]]] = {}
    for verdict in qs:
        if verdict.id in existing:
            continue
        signal_date = signal_session(verdict.created_at)
        decision: dict[str, Any] = {"passed": True, "score": None, "reasons": [], "snapshot": {}}
        if gate:
            if signal_date not in universe_cache:
                universe_cache[signal_date] = universe_as_of(signal_date)
            decision = evaluate_entry_v2(
                verdict.company, signal_date, rows=universe_cache[signal_date]
            )
            if not decision["passed"]:
                continue
        bars = _bars(verdict.company.pk, signal_date)
        atr_value = _atr_at(bars, signal_date)
        if atr_value is None or not bars:
            continue
        result = simulate_trade(
            bars=[{**row, "date": row["trade_date"]} for row in bars],
            signal_date=signal_date,
            entry_after=verdict.created_at.date(),
            atr=atr_value,
            fair_value=(decision.get("snapshot") or {}).get("fair_value"),
        )
        if result["status"] == "NO_ENTRY":
            continue
        shadow = ShadowTrade(
            verdict=verdict,
            company=verdict.company,
            strategy_version="v2",
            # La versión de señal es el contrato operativo, no el prompt LLM.
            signal_version="v1",
            mode=ShadowTrade.Mode.RETRO,
            signal_date=signal_date,
            score=decision.get("score"),
            gate_reasons=list(decision.get("reasons") or []),
            feature_snapshot=_jsonable(decision.get("snapshot") or {}),
            entry_date=result["entry_date"],
            entry_price=Decimal(str(round(result["entry_price"], 4))),
            shares=Decimal(str(round(result["shares"], 4))),
            notional=Decimal(str(round(result["shares"] * result["entry_price"], 2))),
            stop_price=Decimal(str(round(result["stop_price"], 4))),
            tp_price=Decimal(str(round(result["tp_price"], 4))),
            trail_after=Decimal(str(round(result["trail_after"], 4))),
            meta={
                "model": verdict.model,
                "verdict": verdict.verdict,
                "prompt_version": verdict.prompt_version or "v1",
                "fair_value": (decision.get("snapshot") or {}).get("fair_value"),
            },
        )
        _decorate(shadow, result, bars[-1]["trade_date"])
        shadow.save()
        created += 1
    return created


def gate_audit(start: date, end: date) -> dict[str, Any]:
    """Cuenta señales aprobadas y motivos de rechazo del gate v2."""
    qs = (
        TribunalVerdict.objects.filter(
            verdict__in=BUY_LEVELS,
            created_at__date__gte=start,
            created_at__date__lte=end,
        )
        .exclude(source__startswith="experiment:")
        .select_related("company")
        .order_by("created_at")
    )
    cache: dict[date, list[dict[str, Any]]] = {}
    reasons: Counter[str] = Counter()
    approved = 0
    total = 0
    for verdict in qs:
        total += 1
        signal_date = signal_session(verdict.created_at)
        if signal_date not in cache:
            cache[signal_date] = universe_as_of(signal_date)
        decision = evaluate_entry_v2(verdict.company, signal_date, rows=cache[signal_date])
        if decision["passed"]:
            approved += 1
        else:
            reasons.update(decision["reasons"])
    return {
        "signals": total,
        "approved": approved,
        "rejected": total - approved,
        "reasons": dict(reasons.most_common()),
    }


def update_shadow(shadow: ShadowTrade, today: date | None = None) -> ShadowTrade:
    today = today or date.today()
    bars = _bars(shadow.company.pk, shadow.signal_date, today)
    atr_value = _atr_at(bars, shadow.signal_date)
    if atr_value is None or not bars:
        return shadow
    result = simulate_trade(
        bars=[{**row, "date": row["trade_date"]} for row in bars],
        signal_date=shadow.signal_date,
        entry_after=shadow.entry_date - timedelta(days=1),
        atr=atr_value,
        fair_value=(shadow.meta or {}).get("fair_value"),
    )
    if result["status"] == "NO_ENTRY":
        return shadow
    _decorate(shadow, result, bars[-1]["trade_date"])
    shadow.save()
    return shadow


def update_open_shadows(today: date | None = None) -> int:
    count = 0
    for shadow in ShadowTrade.objects.filter(status=ShadowTrade.Status.OPEN):
        update_shadow(shadow, today)
        count += 1
    return count


def _bucket(shadows: list[ShadowTrade]) -> dict[str, Any]:
    alphas = [float(s.alpha_pct) for s in shadows if s.alpha_pct is not None]
    wins = [s for s in shadows if s.pnl_pct is not None and s.pnl_pct > 0]

    def cash_pnl(shadow: ShadowTrade) -> float:
        if shadow.exit_price is not None and shadow.entry_price and shadow.shares:
            return float(shadow.exit_price - shadow.entry_price) * float(shadow.shares)
        return float(shadow.notional or 0) * float(shadow.pnl_pct or 0) / 100

    gross_win = sum(max(cash_pnl(s), 0.0) for s in shadows)
    gross_loss = abs(sum(min(cash_pnl(s), 0.0) for s in shadows))
    return {
        **summarize(alphas),
        "closed": len(shadows),
        "hit_rate_pct": round(len(wins) / len(shadows) * 100, 1) if shadows else None,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
    }


def shadow_report() -> dict[str, Any]:
    closed = list(ShadowTrade.objects.filter(status=ShadowTrade.Status.CLOSED))
    return {
        "total": ShadowTrade.objects.count(),
        "open": ShadowTrade.objects.filter(status=ShadowTrade.Status.OPEN).count(),
        "by_mode": {
            mode: _bucket([s for s in closed if s.mode == mode]) for mode in ShadowTrade.Mode.values
        },
        "by_signal_version": {
            version: _bucket([s for s in closed if s.signal_version == version])
            for version in sorted({s.signal_version for s in closed})
        },
    }
