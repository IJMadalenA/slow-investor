"""Scoreboard de ballenas (F56.d): señales históricas por filer.

Stub deliberado: cuenta las señales emitidas por cada filer para preparar el
cálculo de alpha/retorno a 30d/90d (patrón VerdictOutcome, F43) cuando la
muestra madure. El retorno por señal requiere precios point-in-time en la
fecha de la señal — bloqueado por datos, no por código.
"""

from __future__ import annotations

from typing import Any

from apps.whales.models import FilerTransaction, WatchedFiler


def filer_scoreboard() -> list[dict[str, Any]]:
    """Señales acumuladas por filer activo, ordenadas por volumen de señales."""
    out: list[dict[str, Any]] = []
    for filer in WatchedFiler.objects.filter(active=True).order_by("name"):
        row: dict[str, Any] = {
            "filer": filer.name,
            "kind": filer.kind,
            "signals": 0,
            "detail": "",
        }
        if filer.kind == WatchedFiler.KIND_SUPERINVESTOR:
            from apps.whales.services.ingest_13f import quarters_delta

            deltas = quarters_delta(filer)
            positive = [d for d in deltas if d["action"] in ("NEW", "ADDED")]
            row["signals"] = len(positive)
            row["detail"] = (
                f"último trimestre {deltas[0]['quarter'] if deltas else '—'}: "
                f"{len(positive)} compras · {len(deltas) - len(positive)} salidas/reducciones"
            )
        elif filer.kind == WatchedFiler.KIND_POLITICIAN:
            txs = FilerTransaction.objects.filter(filer=filer)
            buys = txs.filter(side="BUY").count()
            row["signals"] = buys
            row["detail"] = f"{buys} compras · {txs.filter(side='SELL').count()} ventas"
        out.append(row)
    out.sort(key=lambda r: -r["signals"])
    return out
