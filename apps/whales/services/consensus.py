"""Consenso de ballenas (F56.d): tres perfiles sobre un mismo ticker.

Agrega la señal de compra de las tres fuentes con datos reales en BD:
- Insiders: compras Form 4 código-P en la ventana (cluster = ≥2 reporteros
  distintos y volumen ≥$10k, umbrales del paper Cohen/Malloy/Pomorski).
- Superinversores: deltas positivos (NEW/ADDED) del último trimestre 13F
  contra filas con issuer_ticker resuelto.
- Políticos: compras STOCK Act de la ventana (amount_range es legal, no
  exacto — no computa en total_buying_power, se documenta).

Nunca lanza: ticker sin datos → payload en cero.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from django.utils import timezone

from apps.whales.models import Filer13FHolding, FilerTransaction, WatchedFiler
from apps.whales.services.ingest_13f import quarters_delta

MIN_CLUSTER_REPORTERS = 2
MIN_CLUSTER_VALUE_USD = 10_000


def _insider_signals_batch(tickers: set[str], since: date) -> dict[str, dict[str, Any]]:
    """Señal de insiders por ticker (Fase A, A-4) — UNA query para todos.

    Compras Form 4 en la ventana, agregadas en memoria por company. La forma
    del payload es idéntica a la del modo unitario; tickers sin datos
    devuelven el payload en cero.
    """
    from apps.filings.models import InsiderTransaction

    tickers_upper = {t.upper() for t in tickers if t}
    out: dict[str, dict[str, Any]] = {
        t: {"count": 0, "total_value_usd": 0.0, "reporters": [], "has_cluster": False}
        for t in tickers_upper
    }
    agg: dict[str, dict[str, Any]] = {}
    rows = InsiderTransaction.objects.filter(
        company__ticker__in=tickers_upper,
        transaction_date__gte=since,
    )
    for row in rows.select_related("company").order_by("-transaction_date"):
        ticker = row.company.ticker
        bucket = agg.setdefault(ticker, {"count": 0, "total": 0.0, "reporters": set()})
        bucket["count"] += 1
        bucket["total"] += float(row.total_value or 0)
        if row.reporter_name:
            bucket["reporters"].add(row.reporter_name)
    for ticker, bucket in agg.items():
        total = round(bucket["total"], 2)
        reporters = sorted(bucket["reporters"])
        out[ticker] = {
            "count": bucket["count"],
            "total_value_usd": total,
            "reporters": reporters,
            "has_cluster": len(reporters) >= MIN_CLUSTER_REPORTERS
            and total >= MIN_CLUSTER_VALUE_USD,
        }
    return out


def _insider_signals(ticker: str, since: date) -> dict[str, Any]:
    from apps.filings.models import InsiderTransaction

    rows = InsiderTransaction.objects.filter(
        company__ticker=ticker.upper(),
        transaction_date__gte=since,
    ).order_by("-transaction_date")
    reporters = {row.reporter_name for row in rows if row.reporter_name}
    total = float(sum(row.total_value or 0 for row in rows))
    return {
        "count": rows.count(),
        "total_value_usd": round(total, 2),
        "reporters": sorted(reporters),
        "has_cluster": len(reporters) >= MIN_CLUSTER_REPORTERS and total >= MIN_CLUSTER_VALUE_USD,
    }


def _superinvestor_signals_batch(tickers: set[str]) -> dict[str, dict[str, Any]]:
    """Deltas positivos por ticker (último trimestre 13F) — UNA pasada por filer.

    B1: los deltas por filer NO dependen del ticker; computarlos por-ticker
    era un N+1 de ~8.000 queries en el cron diario. Aquí: 2 queries por filer
    (deltas + holdings del trimestre) y agrupación en memoria.
    """
    tickers_upper = {t.upper() for t in tickers if t}
    out: dict[str, dict[str, Any]] = {t: {"count": 0, "filers": []} for t in tickers_upper}
    for filer in WatchedFiler.objects.filter(kind=WatchedFiler.KIND_SUPERINVESTOR, active=True):
        deltas = quarters_delta(filer)
        if not deltas:
            continue
        quarter = deltas[0]["quarter"]
        holdings = {
            (h.issuer_name, h.cusip): h
            for h in Filer13FHolding.objects.filter(filer=filer, quarter=quarter)
        }
        for d in deltas:
            # D8: UNKNOWN_BASELINE se lista con transparencia pero NO cuenta
            # como señal de compra confirmada.
            is_confirmed_buy = d["action"] in ("NEW", "ADDED")
            if not is_confirmed_buy and d["action"] != "UNKNOWN_BASELINE":
                continue
            holding = holdings.get((d["issuer_name"], d["cusip"]))
            if holding is None or not holding.issuer_ticker:
                continue
            ticker = holding.issuer_ticker.upper()
            if ticker not in tickers_upper:
                continue
            out[ticker]["filers"].append(
                {
                    "filer": filer.name,
                    "action": d["action"],
                    "shares": d["shares"],
                    "shares_prev": d["shares_prev"],
                    "value_usd": d["value_usd"],
                    "quarter": d["quarter"],
                }
            )
            if is_confirmed_buy:
                out[ticker]["count"] += 1
    return out


def _superinvestor_signals(ticker: str) -> dict[str, Any]:
    return _superinvestor_signals_batch({ticker.upper()})[ticker.upper()]


def _politician_signals_batch(tickers: set[str], since: date) -> dict[str, dict[str, Any]]:
    """Señal de políticos por ticker (Fase A, A-4) — UNA query para todos."""
    tickers_upper = {t.upper() for t in tickers if t}
    out: dict[str, dict[str, Any]] = {t: {"count": 0, "filers": []} for t in tickers_upper}
    rows = FilerTransaction.objects.filter(ticker__in=tickers_upper, side="BUY", tx_date__gte=since)
    for row in rows.select_related("filer").order_by("-tx_date"):
        bucket = out.setdefault(row.ticker.upper(), {"count": 0, "filers": []})
        bucket["filers"].append(
            {"filer": row.filer.name, "tx_date": str(row.tx_date), "amount_range": row.amount_range}
        )
        bucket["count"] += 1
    return out


def _politician_signals(ticker: str, since: date) -> dict[str, Any]:
    return _politician_signals_batch({ticker.upper()}, since)[ticker.upper()]


def get_whale_consensus(ticker: str, days: int = 90) -> dict[str, Any]:
    """Consenso cruzado de compra sobre un ticker. Nunca lanza."""
    symbol = ticker.strip().upper()
    since = timezone.now().date() - timedelta(days=max(days, 1))

    insiders = _insider_signals(symbol, since)
    superinvestors = _superinvestor_signals(symbol)
    politicians = _politician_signals(symbol, since)

    whale_count = len(insiders["reporters"]) + superinvestors["count"] + politicians["count"]
    total_buying_power = round(
        insiders["total_value_usd"] + sum(f["value_usd"] for f in superinvestors["filers"]),
        2,
    )  # políticos: amount_range es legal, no exacto — excluido del cómputo

    return {
        "ticker": symbol,
        "whale_count": whale_count,
        "total_buying_power": total_buying_power,
        "has_cluster": insiders["has_cluster"],
        "insiders": insiders,
        "superinvestors": superinvestors,
        "politicians": politicians,
    }


def whale_note(ticker: str, days: int = 90) -> str:
    """Línea [SYSTEM FLAG] para el módulo QUANT del Tribunal. "" si sin señal."""
    consensus = get_whale_consensus(ticker, days)
    if consensus["whale_count"] == 0:
        return ""
    parts: list[str] = []
    insiders = consensus["insiders"]
    if insiders["count"]:
        parts.append(f"insiders {insiders['count']}x ${insiders['total_value_usd']:,.0f}")
    supers = consensus["superinvestors"]
    if supers["count"]:
        names = ", ".join(f["filer"] for f in supers["filers"][:3])
        parts.append(f"superinvestors {supers['count']}x ({names})")
    pols = consensus["politicians"]
    if pols["count"]:
        names = ", ".join(f["filer"] for f in pols["filers"][:3])
        parts.append(f"politicians {pols['count']}x ({names})")
    cluster = " · CLUSTER INSIDER" if consensus["has_cluster"] else ""
    return f"[SYSTEM FLAG: WHALE CONSENSUS x{consensus['whale_count']}]{cluster} " + " · ".join(
        parts
    )
