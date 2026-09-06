"""Ranking del bucle de descubrimiento (F34/F34.6).

F3: regla de negocio "compra primero según escala oficial del Tribunal,
tiebreak FCF yield desc" — antes acoplada a la CLI hunt.
"""

from __future__ import annotations

from typing import Any

from apps.supply_chain.services.tribunal import SIX_LEVELS

VERDICT_RANK = {level: index for index, level in enumerate(SIX_LEVELS)}

# Eval T11 (flash): 6 tickers, $0.024 → ~$0.004/tribunal. Fase LLM: la flota
# de 3 modelos manda el Tribunal a DeepSeek V4 Pro (25x flash) — estimado
# ~$0.025/tribunal (5 roles x ~3k in + 0.5k out); el Juez (Kimi K3) solo
# entra por compuerta y queda en SystemEvent, no en este promedio.
COST_PER_TICKER = 0.025


def rank_survivors(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ordena el ranking: compra primero (escala oficial) y dentro, FCF yield desc.

    SKIP/ERROR/veredictos no parseables caen al final.
    """

    def sort_key(row: dict[str, Any]) -> tuple[int, float]:
        verdict = str(row.get("verdict") or "")
        rank = VERDICT_RANK.get(verdict, len(SIX_LEVELS))
        fcf = row.get("fcfYieldTTM")
        return (rank, -(float(fcf) if isinstance(fcf, (int, float)) else 0.0))

    return sorted(rows, key=sort_key)
