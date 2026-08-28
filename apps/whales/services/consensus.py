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


def _superinvestor_signals(ticker: str) -> dict[str, Any]:
    """Deltas positivos del último trimestre, filer a filer, ticker resuelto."""
    from apps.filings.models import Company

    company = Company.objects.filter(ticker=ticker.upper()).first()
    if company is None:
        return {"count": 0, "filers": []}
    out: list[dict[str, Any]] = []
    for filer in WatchedFiler.objects.filter(kind=WatchedFiler.KIND_SUPERINVESTOR, active=True):
        for d in quarters_delta(filer):
            holding = Filer13FHolding.objects.filter(
                filer=filer, quarter=d["quarter"], issuer_name=d["issuer_name"]
            ).first()
            if holding is None or not holding.issuer_ticker:
                continue
            if holding.issuer_ticker.upper() != ticker.upper():
                continue
            if d["action"] in ("NEW", "ADDED"):
                out.append(
                    {
                        "filer": filer.name,
                        "action": d["action"],
                        "shares": d["shares"],
                        "shares_prev": d["shares_prev"],
                        "value_usd": d["value_usd"],
                        "quarter": d["quarter"],
                    }
                )
    return {"count": len(out), "filers": out}


def _politician_signals(ticker: str, since: date) -> dict[str, Any]:
    rows = FilerTransaction.objects.filter(
        ticker=ticker.upper(), side="BUY", tx_date__gte=since
    ).order_by("-tx_date")
    return {
        "count": rows.count(),
        "filers": [
            {"filer": row.filer.name, "tx_date": str(row.tx_date), "amount_range": row.amount_range}
            for row in rows
        ],
    }


def get_whale_consensus(ticker: str, days: int = 90) -> dict[str, Any]:
    """Consenso cruzado de compra sobre un ticker. Nunca lanza."""
    symbol = ticker.strip().upper()
    since = timezone.now().date() - timedelta(days=max(days, 1))

    insiders = _insider_signals(symbol, since)
    superinvestors = _superinvestor_signals(symbol)
    politicians = _politician_signals(symbol, since)

    whale_count = (
        len(insiders["reporters"]) + len(superinvestors["filers"]) + len(politicians["filers"])
    )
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
