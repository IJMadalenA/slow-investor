"""Series macro del H5: ingesta y cobertura (Fase 0).

Aisladas de `DailyPrice`: estas series no se operan. La cobertura cruza los
veredictos BUY con el último cierre de régimen disponible (tolerancia de fin
de semana) para decidir si el estudio tiene potencia estadística.
"""

from __future__ import annotations

from bisect import bisect_right
from datetime import date, timedelta
from typing import Any

from django.db.models import Count, Max, Min
from django.utils import timezone

from apps.market.models import MarketSeries
from apps.market.services.prices import fetch_historical, parse_trade_date
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services.tribunal import BUY_LEVELS

SERIES: tuple[str, ...] = ("SPY", "QQQ", "IWM", "TLT", "HYG", "UUP", "^VIX", "^VIX3M")
# ^VIX3M es opcional: si el proveedor no lo sirve, R2 se descarta y el resto vive.
REQUIRED: tuple[str, ...] = ("SPY", "QQQ", "IWM", "TLT", "HYG", "UUP", "^VIX")

MIN_TRADES = 300
MIN_DATES = 60
ANCHOR_TOLERANCE_DAYS = 3


def backfill(symbols: tuple[str, ...] = SERIES, years: int = 3) -> dict[str, Any]:
    """Descarga e inserta las series. Idempotente: re-correr no duplica."""
    end = timezone.localdate()
    start = end - timedelta(days=365 * years)
    report: dict[str, Any] = {
        "start": str(start),
        "end": str(end),
        "symbols": {},
        "created": 0,
        "errors": [],
    }
    for symbol in symbols:
        try:
            rows = fetch_historical(symbol, start_date=str(start), end_date=str(end), ttl=0)
        except Exception as exc:  # proveedor caído: una serie no tumba el lote
            report["errors"].append(f"{symbol}: {type(exc).__name__}: {str(exc)[:120]}")
            report["symbols"][symbol] = {"rows": 0, "created": 0, "first": None, "last": None}
            continue
        payload: dict[date, float] = {}
        for item in rows:
            trade_date = parse_trade_date(item)
            close = item.get("close")
            if trade_date is None or close is None:
                continue
            value = float(close)
            if value > 0:
                payload[trade_date] = value
        before = MarketSeries.objects.filter(symbol=symbol).count()
        MarketSeries.objects.bulk_create(
            [
                MarketSeries(symbol=symbol, trade_date=d, close=c, source="yfinance")
                for d, c in sorted(payload.items())
            ],
            ignore_conflicts=True,
        )
        after = MarketSeries.objects.filter(symbol=symbol).count()
        report["created"] += after - before
        report["symbols"][symbol] = {
            "rows": len(payload),
            "created": after - before,
            "first": str(min(payload)) if payload else None,
            "last": str(max(payload)) if payload else None,
        }
    return report


def coverage() -> dict[str, Any]:
    """Cruza los veredictos BUY con el régimen disponible.

    Un veredicto cuenta si TODAS las series requeridas tienen dato en el
    último cierre anterior (o igual) a su fecha, con tolerancia de 3 días
    por fin de semana. `trades` cuenta pares (empresa, fecha): dos veredictos
    del mismo nombre el mismo día son una sola operación.
    """
    by_symbol: dict[str, set[date]] = {
        symbol: set(MarketSeries.objects.filter(symbol=symbol).values_list("trade_date", flat=True))
        for symbol in REQUIRED
    }
    full_dates: list[date] = sorted(set.intersection(*by_symbol.values())) if by_symbol else []

    rows = list(
        TribunalVerdict.objects.filter(verdict__in=BUY_LEVELS).values_list(
            "created_at__date", "company_id"
        )
    )
    covered_pairs: set[tuple[date, Any]] = set()
    covered_rows = 0
    covered_dates: set[date] = set()
    for verdict_date, company_id in rows:
        index = bisect_right(full_dates, verdict_date) - 1
        if index < 0:
            continue
        anchor = full_dates[index]
        if (verdict_date - anchor).days > ANCHOR_TOLERANCE_DAYS:
            continue
        covered_rows += 1
        covered_dates.add(verdict_date)
        covered_pairs.add((verdict_date, company_id))

    series_stats = {
        symbol: MarketSeries.objects.filter(symbol=symbol).aggregate(
            rows=Count("id"), first=Min("trade_date"), last=Max("trade_date")
        )
        for symbol in SERIES
    }
    trades = len(covered_pairs)
    return {
        "buy_rows": len(rows),
        "buy_dates": len({d for d, _ in rows}),
        "trades": trades,
        "dates": len(covered_dates),
        "coverage_pct": round(covered_rows / len(rows) * 100, 1) if rows else 0.0,
        "full_dates": len(full_dates),
        "range": [str(full_dates[0]), str(full_dates[-1])] if full_dates else None,
        "series": {
            symbol: {
                "rows": stat["rows"] or 0,
                "first": str(stat["first"]) if stat["first"] else None,
                "last": str(stat["last"]) if stat["last"] else None,
            }
            for symbol, stat in series_stats.items()
        },
        "gate": {
            "min_trades": MIN_TRADES,
            "min_dates": MIN_DATES,
            "passes": trades >= MIN_TRADES and len(covered_dates) >= MIN_DATES,
        },
    }


def format_coverage(report: dict[str, Any]) -> str:
    lines = [
        "COBERTURA H5",
        f"Rango régimen: {report['range']} ({report['full_dates']} sesiones completas)",
        f"Veredictos BUY: {report['buy_rows']} filas · {report['buy_dates']} fechas",
        f"Cohorte cruzada: {report['trades']} trades · {report['dates']} fechas · "
        f"{report['coverage_pct']}% de cobertura",
    ]
    for symbol, stat in report["series"].items():
        lines.append(f"  {symbol:<7} {stat['rows']:>5} filas {stat['first']} .. {stat['last']}")
    gate = report["gate"]
    verdict = "PASA" if gate["passes"] else "FALLA"
    lines.append(
        f"GATE: {verdict} (mínimo {gate['min_trades']} trades / {gate['min_dates']} fechas)"
    )
    return "\n".join(lines)
