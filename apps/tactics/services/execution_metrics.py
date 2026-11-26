"""Línea base de ejecución (etapa 00 del refactor experimental).

Analizador de SOLO LECTURA sobre TradeBlueprint, Position, DailyPrice,
SystemEvent y TradeAutopsy. No escribe, no llama al broker: la cuenta se
inyecta. Responde por qué el rendimiento es bajo antes de mover una palanca.

Bloques: tesoro real vs nominal, ocupación/heat, embudo y abortos, fills del
LIMIT, resultados por causa y tiempo en mercado.
"""

from __future__ import annotations

import statistics
import unicodedata
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.utils import timezone

from apps.core.models import SystemEvent
from apps.market.models import DailyPrice
from apps.supply_chain.models import VerdictOutcome
from apps.supply_chain.services.tribunal import BUY_LEVELS
from apps.tactics.models import TradeBlueprint
from apps.tactics.services.blueprint import equity_base
from apps.tactics.services.sizing import PORTFOLIO_HEAT_MAX_PCT

_DEAD_ORDER_STATUS = (
    TradeBlueprint.OrderStatus.CANCELLED,
    TradeBlueprint.OrderStatus.REJECTED,
)

# Clasificador de abortos por prefijo del mensaje. El dedup de SystemEvent
# colapsa el mismo mundo: los conteos son cota inferior, no tasa por día.
_ABORT_CAUSES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "datos",
        ("sin atr", "volatilidad degenerada", "sin precio de entrada"),
    ),
    (
        "valoracion",
        ("sin ancla fundamental", "sin margen de seguridad", "penny stock"),
    ),
    ("heat", ("limite de calor",)),
    ("sizing/cap", ("sin acciones dimensionables", "aborted_by_risk", "cap agregado")),
    ("compuerta_b", ("veto del juez", "juez inaccesible", "sin buying power")),
    ("equity", ("sin equity base",)),
)


def _period(days: int) -> tuple[date, date]:
    end = timezone.localdate()
    return end - timedelta(days=max(1, days) - 1), end


def _dec(value: Any) -> Decimal:
    return Decimal(str(value or 0))


def _pct(numerator: Any, denominator: Any) -> float | None:
    num, den = _dec(numerator), _dec(denominator)
    if den == 0:
        return None
    return round(float(num / den * 100), 2)


def _ratio(numerator: Any, denominator: Any) -> float | None:
    num, den = _dec(numerator), _dec(denominator)
    if den == 0:
        return None
    return round(float(num / den), 3)


def _is_live(bp: TradeBlueprint) -> bool:
    """Misma definición que heat_used: intención viva o riesgo real sin salida."""
    if bp.oco_resolved_at is not None or bp.order_status in _DEAD_ORDER_STATUS:
        return False
    if bp.status == TradeBlueprint.Status.GENERATED:
        return True
    return bp.order_status == TradeBlueprint.OrderStatus.FILLED


def _normalize(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in folded if not unicodedata.combining(ch))


def abort_cause(message: str) -> str:
    """Causa de un aborto por prefijo; 'otro' si el texto no encaja."""
    text = _normalize(message)
    for cause, prefixes in _ABORT_CAUSES:
        if any(prefix in text for prefix in prefixes):
            return cause
    return "otro"


def _treasury(account: dict[str, Any] | None) -> dict[str, Any]:
    nominal = _dec(getattr(settings, "TACTICAL_NOMINAL_EQUITY", 0))
    equity, source = equity_base()
    if account is None:
        return {
            "status": "SIN_BROKER",
            "equity": float(equity),
            "source": source,
            "nominal": float(nominal),
            "delta_pct": None,
            "alert": False,
            "cash": None,
            "buying_power": None,
            "last_equity": None,
        }
    broker_equity = _dec(account.get("equity"))
    delta = _pct(nominal - broker_equity, broker_equity)
    return {
        "status": "OK",
        "equity": float(broker_equity),
        "source": "broker",
        "nominal": float(nominal),
        "delta_pct": delta,
        "alert": delta is not None and abs(delta) > 10,
        "cash": float(_dec(account.get("cash"))),
        "buying_power": float(_dec(account.get("buying_power"))),
        "last_equity": float(_dec(account.get("last_equity"))),
    }


def _reference_equity(account: dict[str, Any] | None) -> Decimal:
    if account is not None and _dec(account.get("equity")) > 0:
        return _dec(account.get("equity"))
    return equity_base()[0]


def _utilization(
    bps: list[TradeBlueprint], days_list: list[date], equity_ref: Decimal, account: dict | None
) -> dict[str, Any]:
    live = [bp for bp in bps if _is_live(bp)]
    deployed = sum((_dec(bp.position_value) for bp in live), Decimal(0))
    heat_now = sum((_dec(bp.capital_at_risk) for bp in live), Decimal(0))

    heat_by_day: dict[date, Decimal] = {d: Decimal(0) for d in days_list}
    for bp in bps:
        if bp.order_status in _DEAD_ORDER_STATUS:
            continue
        start = bp.created_at.date()
        end = bp.oco_resolved_at.date() if bp.oco_resolved_at else days_list[-1]
        for d in days_list:
            if start <= d < end:
                heat_by_day[d] += _dec(bp.capital_at_risk)

    heat_pcts = [pct for d in days_list if (pct := _pct(heat_by_day[d], equity_ref)) is not None]
    cap = float(PORTFOLIO_HEAT_MAX_PCT)
    idle = None
    if account is not None and _dec(account.get("equity")) > 0:
        idle = _pct(account.get("cash"), account.get("equity"))

    return {
        "status": "OK" if equity_ref > 0 else "SIN_DATOS",
        "deployed_cost": float(deployed),
        "heat_now": float(heat_now),
        "heat_pct": _pct(heat_now, equity_ref),
        "heat_cap_pct": cap,
        "idle_pct": idle,
        "heat_peak_pct": round(max(heat_pcts), 2) if heat_pcts else None,
        "heat_median_pct": round(statistics.median(heat_pcts), 2) if heat_pcts else None,
        "days_above_90pct": sum(1 for p in heat_pcts if p >= cap * 0.9),
        "days": len(days_list),
    }


def _funnel(days_start: date, bps: list[TradeBlueprint]) -> dict[str, Any]:
    buys = VerdictOutcome.objects.filter(
        created_at__date__gte=days_start, verdict__verdict__in=BUY_LEVELS
    ).count()
    aborts = SystemEvent.objects.filter(
        kind=SystemEvent.Kind.TACTICS,
        dedup_key__contains=":ABORT:",
        created_at__date__gte=days_start,
    ).values_list("message", flat=True)
    causes = Counter(abort_cause(message) for message in aborts)
    return {
        "status": "OK",
        "buy_verdicts": buys,
        "blueprints_by_status": dict(Counter(bp.status for bp in bps)),
        "blueprints_by_order_status": dict(Counter(bp.order_status or "(sin orden)" for bp in bps)),
        "aborts": {
            "by_cause": dict(causes.most_common()),
            "total_distinct": sum(causes.values()),
            "lower_bound": True,
        },
    }


def _prices_by_company(
    company_ids: set[Any], start: date, end: date
) -> dict[Any, list[tuple[date, float, float | None]]]:
    # El close previo a la creación reconstruye la distancia real de entrada:
    # entry_price == limit_price en el blueprint, así que restarlos siempre da 0.
    rows = (
        DailyPrice.objects.filter(
            company_id__in=company_ids,
            trade_date__gte=start - timedelta(days=10),
            trade_date__lte=end + timedelta(days=30),
            low__isnull=False,
        )
        .order_by("company_id", "trade_date")
        .values_list("company_id", "trade_date", "low", "close")
    )
    grouped: dict[Any, list[tuple[date, float, float | None]]] = defaultdict(list)
    for company_id, trade_date, low, close in rows:
        if low is None:  # el filtro low__isnull=False lo garantiza; ty no lo sabe
            continue
        grouped[company_id].append(
            (trade_date, float(low), float(close) if close is not None else None)
        )
    return grouped


def _fills(bps: list[TradeBlueprint], start: date, end: date) -> dict[str, Any]:
    # GTC marca la intención en reposo; al llenar pasa a GENERATED pero
    # conserva entry_tif, así que el histórico de reposo se reconstruye.
    resting = [bp for bp in bps if bp.entry_tif == TradeBlueprint.TIF.GTC]
    company_ids = {bp.outcome.verdict.company_id for bp in resting}
    prices = _prices_by_company(company_ids, start, end)

    evaluable: list[dict[str, Any]] = []
    for bp in resting:
        created = bp.created_at.date()
        series = prices.get(bp.outcome.verdict.company_id, [])
        future = [(d, low) for d, low, _close in series if d > created]
        if len(future) < 5:
            continue
        limit = float(bp.limit_price)
        cross = [i + 1 for i, (_d, low) in enumerate(future[:10]) if low <= limit]
        # Cierre previo a la creación = precio de mercado al firmar. entry_price
        # del blueprint es el propio limit, por eso no sirve como referencia.
        closes = [close for d, _low, close in series if d <= created and close is not None]
        market = closes[-1] if closes else float(bp.entry_price)
        evaluable.append(
            {
                "real": bp.order_status == TradeBlueprint.OrderStatus.FILLED,
                "sim5": any(low <= limit for _, low in future[:5]),
                "sim10": bool(cross),
                "days_to_fill": cross[0] if cross else None,
                "distance_atr": _ratio(_dec(market) - _dec(bp.limit_price), bp.atr_value),
            }
        )

    n = len(evaluable)
    real = sum(1 for row in evaluable if row["real"])
    sim5 = sum(1 for row in evaluable if row["sim5"])
    sim10 = sum(1 for row in evaluable if row["sim10"])
    fill_days = [row["days_to_fill"] for row in evaluable if row["days_to_fill"]]
    distances = [row["distance_atr"] for row in evaluable if row["distance_atr"] is not None]
    real_pct = _pct(real, n)
    sim5_pct = _pct(sim5, n)
    return {
        "status": "OK" if n else "SIN_DATOS",
        "resting": len(resting),
        "evaluable": n,
        "fill_real": real,
        "fill_rate_real_pct": real_pct,
        "fill_sim5_pct": sim5_pct,
        "fill_sim10_pct": _pct(sim10, n),
        "fill_gap_pp": round(sim5_pct - real_pct, 2)
        if sim5_pct is not None and real_pct is not None
        else None,
        "median_days_to_fill": statistics.median(fill_days) if fill_days else None,
        "median_distance_atr": round(statistics.median(distances), 2) if distances else None,
    }


def _results(bps: list[TradeBlueprint]) -> dict[str, Any]:
    resolved = [bp for bp in bps if bp.oco_resolved_at is not None]
    rows: list[dict[str, Any]] = []
    classifications = Counter()
    for bp in resolved:
        entry = _dec(bp.broker_filled_avg_price or bp.entry_price)
        exit_price = _dec(bp.exit_price)
        if entry <= 0 or bp.exit_price is None:
            continue
        pnl_pct = float((exit_price - entry) / entry * 100)
        qty = _dec(bp.broker_filled_qty or bp.shares)
        autopsy = getattr(bp.position, "autopsy", None) if bp.position is not None else None
        if autopsy is not None:
            classifications[autopsy.classification] += 1
        rows.append(
            {
                "exit_kind": bp.exit_kind or "(sin salida)",
                "pnl_pct": round(pnl_pct, 2),
                "pnl_usd": float((exit_price - entry) * qty),
                "r_multiple": _ratio(exit_price - entry, bp.stop_distance),
                "days": (bp.oco_resolved_at.date() - bp.created_at.date()).days,
            }
        )

    pnls = [row["pnl_pct"] for row in rows]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    win_rate = _pct(len(wins), len(pnls))
    avg_win = statistics.mean(wins) if wins else 0.0
    avg_loss = statistics.mean(losses) if losses else 0.0
    expectancy = None
    if pnls and win_rate is not None:
        expectancy = round(win_rate / 100 * avg_win + (1 - win_rate / 100) * avg_loss, 2)
    r_values = [row["r_multiple"] for row in rows if row["r_multiple"] is not None]
    return {
        "status": "OK" if rows else "SIN_DATOS",
        "n": len(rows),
        "tp": sum(1 for row in rows if row["exit_kind"] == "TP"),
        "sl": sum(1 for row in rows if row["exit_kind"] == "SL"),
        "win_rate_pct": win_rate,
        "avg_win_pct": round(avg_win, 2) if wins else None,
        "avg_loss_pct": round(avg_loss, 2) if losses else None,
        "expectancy_pct": expectancy,
        "median_pnl_pct": round(statistics.median(pnls), 2) if pnls else None,
        "mean_r": round(statistics.mean(r_values), 2) if r_values else None,
        "median_days": statistics.median([row["days"] for row in rows]) if rows else None,
        "classifications": dict(classifications),
    }


def _exposure(
    bps: list[TradeBlueprint],
    days_list: list[date],
    equity_ref: Decimal,
) -> dict[str, Any]:
    covered: set[date] = set()
    capital_days = Decimal(0)
    for bp in bps:
        if bp.order_status != TradeBlueprint.OrderStatus.FILLED:
            continue
        start = max(bp.created_at.date(), days_list[0])
        end = min(bp.oco_resolved_at.date() if bp.oco_resolved_at else days_list[-1], days_list[-1])
        if end < start:
            continue
        span = (end - start).days + 1
        covered.update(d for d in days_list if start <= d <= end)
        capital_days += _dec(bp.position_value) * span

    resolved_days = [
        (bp.oco_resolved_at.date() - bp.created_at.date()).days
        for bp in bps
        if bp.oco_resolved_at is not None
    ]
    return {
        "status": "OK" if days_list else "SIN_DATOS",
        "days_with_position": len(covered),
        "coverage_pct": _pct(len(covered), len(days_list)),
        "capital_days_pct": _pct(capital_days, equity_ref * len(days_list))
        if equity_ref > 0
        else None,
        "median_holding_days": statistics.median(resolved_days) if resolved_days else None,
    }


def build_report(days: int = 90, *, account: dict[str, Any] | None = None) -> dict[str, Any]:
    """Informe completo de ejecución. Solo lectura; el broker se inyecta."""
    start, end = _period(days)
    days_list = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    bps = list(
        TradeBlueprint.objects.filter(created_at__date__gte=start).select_related(
            "position",
            "position__autopsy",
            "outcome__verdict",
        )
    )
    equity_ref = _reference_equity(account)
    return {
        "period": {"days": days, "start": start.isoformat(), "end": end.isoformat()},
        "treasury": _treasury(account),
        "utilization": _utilization(bps, days_list, equity_ref, account),
        "funnel": _funnel(start, bps),
        "fills": _fills(bps, start, end),
        "results": _results(bps),
        "exposure": _exposure(bps, days_list, equity_ref),
    }


def _fmt(value: Any, suffix: str = "") -> str:
    return "—" if value is None else f"{value}{suffix}"


def format_report(report: dict[str, Any]) -> str:
    """Markdown legible en consola y en `docs/refactor/baselines/`."""
    t = report["treasury"]
    u = report["utilization"]
    f = report["funnel"]
    fills = report["fills"]
    r = report["results"]
    e = report["exposure"]
    causes = ", ".join(f"{k}={v}" for k, v in f["aborts"]["by_cause"].items()) or "—"
    lines = [
        f"# Línea base de ejecución — {report['period']['start']} → {report['period']['end']}",
        "",
        "## Tesoro",
        f"- Broker: {t['status']} · equity {_fmt(t['equity'])} · nominal {_fmt(t['nominal'])}",
        f"- Delta nominal vs broker: {_fmt(t['delta_pct'], '%')}"
        + ("  ⚠ ALERTA" if t["alert"] else ""),
        f"- Cash {_fmt(t['cash'])} · buying power {_fmt(t['buying_power'])}",
        "",
        "## Ocupación y heat",
        f"- Desplegado al costo: {_fmt(u['deployed_cost'])} · ocioso: {_fmt(u['idle_pct'], '%')}",
        f"- Heat: {_fmt(u['heat_pct'], '%')} de {u['heat_cap_pct']}% · "
        f"pico {_fmt(u['heat_peak_pct'], '%')} · "
        f"días ≥90% del cap: {u['days_above_90pct']}/{u['days']}",
        "",
        "## Embudo",
        f"- Veredictos BUY: {f['buy_verdicts']} · pólizas: {f['blueprints_by_status']}",
        f"- Abortos distintos (cota inferior): {f['aborts']['total_distinct']} · {causes}",
        "",
        "## Fills del LIMIT",
        f"- RESTING {fills['resting']} · evaluables {fills['evaluable']} · "
        f"fill real {_fmt(fills['fill_rate_real_pct'], '%')} · "
        f"simulado 5d {_fmt(fills['fill_sim5_pct'], '%')} · "
        f"gap {_fmt(fills['fill_gap_pp'], ' pp')}",
        f"- Días hasta fill: {_fmt(fills['median_days_to_fill'])} · "
        f"distancia media {_fmt(fills['median_distance_atr'])} ATR",
        "",
        "## Resultados por causa",
        f"- Cerradas {r['n']} · TP {r['tp']} · SL {r['sl']} · "
        f"win rate {_fmt(r['win_rate_pct'], '%')}",
        f"- Expectancy {_fmt(r['expectancy_pct'], '%')} · R medio {_fmt(r['mean_r'])} · "
        f"días {_fmt(r['median_days'])}",
        f"- Autopsias: {r['classifications'] or '—'}",
        "",
        "## Tiempo en mercado",
        f"- Días con posición {e['days_with_position']}/{u['days']} "
        f"({_fmt(e['coverage_pct'], '%')}) · capital-días {_fmt(e['capital_days_pct'], '%')}",
        f"- Permanencia mediana: {_fmt(e['median_holding_days'])} días",
    ]
    return "\n".join(lines)
