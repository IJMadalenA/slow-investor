"""Diagnóstico alpha-first: señales, factores, salidas y benchmarks.

Uso:
    uv run python scripts/diagnose_alpha.py --horizon 30
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

import django

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
django.setup()

from django.utils import timezone

from apps.fundamentals.services.point_in_time import factor_snapshot_as_of
from apps.market.models import DailyPrice
from apps.market.services.sessions import first_session_on_or_after, signal_session
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services.outcomes import fast_result_valid
from apps.supply_chain.services.alpha import (
    price_on,
    price_on_date,
    sessions_after,
    spy_regime,
    spy_return,
    spy_return_exact,
)
from apps.supply_chain.services.diagnostics import (
    decile_spread,
    group_stats,
    spearman,
)
from apps.tactics.models import TradeBlueprint

BUY_LEVELS = {"STRONG_BUY", "BUY", "SPECULATIVE_BUY"}
SELL_LEVELS = {"WEAK_SELL", "SELL", "TOXIC"}
FACTOR_KEYS = (
    "piotroski",
    "altman",
    "valuation_margin",
    "roe",
    "gross_margin",
    "fcf_margin",
    "momentum_6m",
    "size_log",
    "price",
    "adv20_usd",
    "supply_score",
)
SUPPLY_SCORE = {
    "HIDDEN BUY": 2.0,
    "HOLD": 0.0,
    "FRAGILE ALERT": -1.0,
    "CONTRARIAN SELL": -2.0,
}


def _adv20(company_id, as_of: date) -> float | None:
    rows = list(
        DailyPrice.objects.filter(company_id=company_id, trade_date__lte=as_of)
        .exclude(close=0)
        .order_by("-trade_date")
        .values("close", "volume")[:20]
    )
    dollars = [
        float(row["close"]) * float(row["volume"])
        for row in rows
        if row["close"] is not None and row["volume"] is not None
    ]
    return sum(dollars) / len(dollars) if len(dollars) >= 5 else None


def _size_bucket(mcap: float | None) -> str:
    if mcap is None:
        return "unknown"
    if mcap < 2e9:
        return "small<2B"
    if mcap < 10e9:
        return "mid2-10B"
    if mcap < 50e9:
        return "large10-50B"
    return "mega>50B"


def _liquidity_bucket(adv: float | None) -> str:
    if adv is None:
        return "unknown"
    if adv < 1e6:
        return "illiquid<1M"
    if adv < 10e6:
        return "thin1-10M"
    if adv < 100e6:
        return "liquid10-100M"
    return "deep>100M"


def _price_bucket(price: float | None) -> str:
    if price is None:
        return "unknown"
    if price < 5:
        return "sub5"
    if price < 20:
        return "5-20"
    if price < 100:
        return "20-100"
    return ">100"


def _sector_returns(months: list[str], horizon: int) -> dict[tuple[str, str], float]:
    """Retorno mediano por sector y mes (aproximación mensual, documentada)."""
    cache: dict[tuple[str, str], float] = {}
    for month in months:
        year, mon = (int(part) for part in month.split("-"))
        start = first_session_on_or_after(date(year, mon, 1))
        if start is None:
            continue
        end = sessions_after(start, horizon)
        if end is None:
            continue
        rows = DailyPrice.objects.filter(trade_date__in=(start, end), close__gt=0).values(
            "company_id", "trade_date", "adj_close", "close", "company__sector"
        )
        by_company: dict[str, dict[date, float]] = defaultdict(dict)
        sectors: dict[str, str] = {}
        for row in rows:
            price = row["adj_close"] if row["adj_close"] is not None else row["close"]
            if price and price > 0:
                by_company[row["company_id"]][row["trade_date"]] = float(price)
                sectors[row["company_id"]] = row["company__sector"] or "Unknown"
        returns: dict[str, list[float]] = defaultdict(list)
        for company_id, prices in by_company.items():
            if start in prices and end in prices and prices[start] > 0:
                returns[sectors[company_id]].append(prices[end] / prices[start] - 1)
        all_returns = [value for values in returns.values() for value in values]
        if all_returns:
            cache[(month, "ALL")] = statistics.median(all_returns)
        for sector, values in returns.items():
            if values:
                cache[(month, sector)] = statistics.median(values)
    return cache


def _signal_rows(horizon: int) -> list[dict]:
    rows: list[dict] = []
    regime_cache: dict[date, str | None] = {}
    verdicts = (
        TribunalVerdict.objects.select_related("company", "outcome")
        .filter(verdict__in=BUY_LEVELS | SELL_LEVELS)
        .exclude(source__startswith="experiment:")
        .order_by("created_at")
    )
    for verdict in verdicts:
        company = verdict.company
        vdate = signal_session(verdict.created_at)
        fast = None
        outcome = getattr(verdict, "outcome", None)
        if outcome is not None:
            candidate = (outcome.fast_results or {}).get(str(horizon))
            if (
                candidate
                and not candidate.get("unmeasurable")
                and fast_result_valid(candidate, vdate)
            ):
                fast = candidate
        if fast is not None:
            base_date = date.fromisoformat(fast["base_date"])
            final_date = date.fromisoformat(fast["final_date"])
            ticker_return = float(fast["ticker_return_pct"])
            market = fast.get("market_return_pct")
            equal_return = float(market) if market is not None else None
        else:
            end = sessions_after(vdate, horizon)
            base = price_on_date(company.ticker, vdate, allow_future=False)
            final = price_on_date(company.ticker, end) if end else None
            if end is None or base is None or final is None or base[1] <= 0:
                continue
            base_date, base_price = base
            final_date, final_price = final
            ticker_return = (final_price / base_price - 1) * 100
            equal_return = None
        spy = spy_return_exact(base_date, final_date)
        if spy is None:
            continue
        if vdate not in regime_cache:
            regime_cache[vdate] = spy_regime(vdate)
        factors = factor_snapshot_as_of(company, vdate) if verdict.verdict in BUY_LEVELS else {}
        mcap = factors.get("market_cap")
        adv = factors.get("adv20_usd") or _adv20(company.id, base_date)
        price = factors.get("price") or price_on(company.ticker, base_date, allow_future=False)
        row = {
            "ticker": company.ticker,
            "verdict": verdict.verdict,
            "model": verdict.model or "unknown",
            "month": vdate.strftime("%Y-%m"),
            "sector": company.sector or "Unknown",
            "vdate": vdate.isoformat(),
            "base_date": base_date.isoformat(),
            "final_date": final_date.isoformat(),
            "ticker_return_pct": round(ticker_return, 2),
            "spy_return_pct": round(spy * 100, 2),
            "alpha_spy": round(ticker_return - spy * 100, 2),
            "alpha_equal": (
                round(ticker_return - equal_return, 2) if equal_return is not None else None
            ),
            "alpha_sector": None,
            "regime": regime_cache[vdate],
            "market_cap": mcap,
            "size_bucket": _size_bucket(mcap),
            "price": price,
            "price_bucket": _price_bucket(price),
            "adv20_usd": adv,
            "liquidity_bucket": _liquidity_bucket(adv),
            "estimated_cost": float(verdict.estimated_cost or 0),
            "has_quant": bool(verdict.quant_report),
            "has_supply": bool(verdict.supply_report),
            "has_geopolitical": bool(verdict.geopolitical_report),
            "has_devil": bool(verdict.devil_report),
            **{key: factors.get(key) for key in FACTOR_KEYS if key != "adv20_usd"},
        }
        row["adv20_usd"] = adv
        row["supply_score"] = SUPPLY_SCORE.get(factors.get("supply_verdict") or "")
        rows.append(row)
    sector_returns = _sector_returns(sorted({row["month"] for row in rows}), horizon)
    for row in rows:
        ret = sector_returns.get((row["month"], row["sector"]))
        if ret is None:
            ret = sector_returns.get((row["month"], "ALL"))
        if ret is not None:
            row["alpha_sector"] = round(row["ticker_return_pct"] - ret * 100, 2)
    return rows


def _exit_rows() -> list[dict]:
    rows: list[dict] = []
    blueprints = (
        TradeBlueprint.objects.filter(exit_kind__in=("SL", "TP"))
        .select_related("position__company", "outcome__verdict__company")
        .order_by("oco_resolved_at")
    )
    for bp in blueprints:
        position = bp.position
        company = position.company if position is not None else bp.outcome.verdict.company
        entry = float(position.average_buy_price) if position is not None else float(bp.entry_price)
        exit_price = float(bp.exit_price) if bp.exit_price is not None else None
        entry_date = (
            position.entry_date if position is not None else bp.outcome.verdict.created_at.date()
        )
        exit_date = (
            bp.oco_resolved_at.date() if bp.oco_resolved_at is not None else bp.updated_at.date()
        )
        if exit_price is None or entry <= 0:
            continue
        spy = spy_return(entry_date, exit_date)
        ret = (exit_price / entry - 1) * 100
        autopsy = getattr(position, "autopsy", None) if position is not None else None
        atr_pct = float(bp.atr_value) / entry * 100 if entry else None
        stop_pct = float(bp.atr_multiple) * atr_pct if atr_pct is not None else None
        mae = float(autopsy.mae_pct) if autopsy and autopsy.mae_pct is not None else None
        mfe = float(autopsy.mfe_pct) if autopsy and autopsy.mfe_pct is not None else None
        recovered_tp = None
        if bp.exit_kind == "SL" and bp.tp_price:
            after = (
                DailyPrice.objects.filter(company=company, trade_date__gt=exit_date)
                .order_by("trade_date")
                .values("high")[:20]
            )
            recovered_tp = any(
                row["high"] is not None and float(row["high"]) >= float(bp.tp_price)
                for row in after
            )
        rows.append(
            {
                "ticker": company.ticker,
                "sector": company.sector or "Unknown",
                "exit_kind": bp.exit_kind,
                "classification": autopsy.classification if autopsy else "sin_autopsia",
                "entry_date": entry_date.isoformat(),
                "exit_date": exit_date.isoformat(),
                "holding_days": (exit_date - entry_date).days,
                "entry_price": round(entry, 4),
                "exit_price": round(exit_price, 4),
                "return_pct": round(ret, 2),
                "spy_return_pct": round(spy * 100, 2) if spy is not None else None,
                "alpha_spy": round(ret - spy * 100, 2) if spy is not None else None,
                "atr_pct": round(atr_pct, 2) if atr_pct is not None else None,
                "stop_pct": round(stop_pct, 2) if stop_pct is not None else None,
                "stop_bucket": (
                    "<=5%"
                    if stop_pct is not None and stop_pct <= 5
                    else "5-10%"
                    if stop_pct is not None and stop_pct <= 10
                    else ">10%"
                    if stop_pct is not None
                    else "unknown"
                ),
                "mae_pct": round(mae, 2) if mae is not None else None,
                "mfe_pct": round(mfe, 2) if mfe is not None else None,
                "wider_25_survives": (
                    mae > -2.5 * atr_pct if mae is not None and atr_pct is not None else None
                ),
                "wider_30_survives": (
                    mae > -3.0 * atr_pct if mae is not None and atr_pct is not None else None
                ),
                "recovered_tp_20": recovered_tp,
            }
        )
    return rows


def _factor_table(rows: list[dict]) -> dict:
    buys = [row for row in rows if row["verdict"] in BUY_LEVELS]
    out = {}
    for factor in FACTOR_KEYS:
        pairs = [
            (float(row[factor]), float(row["alpha_spy"]))
            for row in buys
            if row.get(factor) is not None and row.get("alpha_spy") is not None
        ]
        ic = spearman([x for x, _ in pairs], [y for _, y in pairs]) if len(pairs) >= 3 else None
        spread = decile_spread(buys, factor, "alpha_spy")
        out[factor] = {
            "n": len(pairs),
            "coverage_pct": round(len(pairs) / len(buys) * 100, 1) if buys else 0,
            "ic": round(ic, 3) if ic is not None else None,
            "decile_spread_pp": round(spread, 2) if spread is not None else None,
        }
    return out


def _benchmark_table(rows: list[dict]) -> dict:
    out: dict[str, dict[str, Any]] = {}
    for key in ("alpha_spy", "alpha_equal", "alpha_sector"):
        values = [float(row[key]) for row in rows if row.get(key) is not None]
        out[key] = {
            "n": len(values),
            "median": round(statistics.median(values), 2) if values else None,
            "mean": round(statistics.mean(values), 2) if values else None,
        }
    if out["alpha_equal"]["median"] is not None and out["alpha_spy"]["median"] is not None:
        out["artifact_equal_minus_spy_pp"] = round(
            out["alpha_equal"]["median"] - out["alpha_spy"]["median"], 2
        )
    return out


def _llm_table(rows: list[dict]) -> dict:
    cost_by_verdict: dict[str, dict] = {}
    for verdict in sorted({row["verdict"] for row in rows}):
        subset = [row for row in rows if row["verdict"] == verdict]
        cost = sum(row["estimated_cost"] for row in subset)
        cost_by_verdict[verdict] = {
            "n": len(subset),
            "cost_total": round(cost, 4),
            "cost_per_signal": round(cost / len(subset), 4) if subset else None,
        }
    presence = {}
    for field in ("has_quant", "has_supply", "has_geopolitical", "has_devil"):
        present = [row["alpha_spy"] for row in rows if row.get(field, False)]
        absent = [row["alpha_spy"] for row in rows if not row.get(field)]
        presence[field] = {
            "present_n": len(present),
            "present_median": round(statistics.median(present), 2) if present else None,
            "absent_n": len(absent),
            "absent_median": round(statistics.median(absent), 2) if absent else None,
        }
    return {
        "cost_total": round(sum(row["estimated_cost"] for row in rows), 4),
        "cost_by_verdict": cost_by_verdict,
        "report_presence": presence,
        "confidence_available": 0,
        "brier": None,
        "note": "confidence histórica no registrada; Brier no calculable",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--horizon", type=int, default=30)
    parser.add_argument("--output", default="docs/alpha-first/diagnostico.json")
    args = parser.parse_args()
    rows = _signal_rows(args.horizon)
    exits = _exit_rows()
    buys = [row for row in rows if row["verdict"] in BUY_LEVELS]
    payload = {
        "generated_at": timezone.now().isoformat(),
        "horizon": args.horizon,
        "n_signals": len(rows),
        "n_buy": len(buys),
        "n_sell": len(rows) - len(buys),
        "signals": rows,
        "attribution": {
            "by_verdict": group_stats(rows, "verdict"),
            "by_sector": group_stats(buys, "sector"),
            "by_size": group_stats(buys, "size_bucket"),
            "by_price": group_stats(buys, "price_bucket"),
            "by_liquidity": group_stats(buys, "liquidity_bucket"),
            "by_regime": group_stats(buys, "regime"),
            "by_model": group_stats(rows, "model"),
            "by_month": group_stats(rows, "month"),
        },
        "factors": _factor_table(rows),
        "exits": {
            "n": len(exits),
            "rows": exits,
            "by_exit_kind": group_stats(exits, "exit_kind"),
            "by_classification": group_stats(exits, "classification"),
            "by_stop": group_stats(exits, "stop_bucket"),
            "by_sector": group_stats(exits, "sector"),
            "median_holding_days": (
                statistics.median([row["holding_days"] for row in exits]) if exits else None
            ),
            "median_mae": (
                statistics.median([row["mae_pct"] for row in exits if row["mae_pct"] is not None])
                if any(row["mae_pct"] is not None for row in exits)
                else None
            ),
            "median_mfe": (
                statistics.median([row["mfe_pct"] for row in exits if row["mfe_pct"] is not None])
                if any(row["mfe_pct"] is not None for row in exits)
                else None
            ),
            "wider_25_survivors": sum(
                1 for row in exits if row["exit_kind"] == "SL" and row["wider_25_survives"]
            ),
            "wider_30_survivors": sum(
                1 for row in exits if row["exit_kind"] == "SL" and row["wider_30_survives"]
            ),
            "recovered_tp_after_sl": sum(1 for row in exits if row["recovered_tp_20"]),
        },
        "benchmarks": _benchmark_table(buys),
        "llm": _llm_table(rows),
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, default=str, ensure_ascii=False))
    print(
        json.dumps(
            {
                "n_signals": payload["n_signals"],
                "n_buy": payload["n_buy"],
                "benchmarks": payload["benchmarks"],
                "output": str(output),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
