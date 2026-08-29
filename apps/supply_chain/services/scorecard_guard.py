"""Vigilante del scorecard (Fase 57, Bloque B): degradación matemática.

El lazo de feedback es NO vinculante: si una fuente o un modelo deja de
acertar, el sistema registra la degradación y avisa — jamás ajusta prompts,
umbrales ni pesos por su cuenta. La soberanía del criterio es del operador.
"""

from __future__ import annotations

from typing import Any

MIN_MATURED = 5  # muestra mínima para que el hit-rate signifique algo
HIT_RATE_FLOOR = 40.0  # por debajo: degradación matemática de la fuente


def audit_scorecard_health() -> list[dict[str, Any]]:
    """Audita by_source y by_model del scorecard; propone auditar los degradados.

    Dedup por huella (entidad + ratio redondeado): solo re-alerta si el
    hit-rate EMPEORA de forma medible — un 35% persistente no spamea.
    """
    from apps.supply_chain.services.inflections import emit_proposal
    from apps.supply_chain.services.outcomes import build_scorecard

    scorecard = build_scorecard()
    proposals: list[dict[str, Any]] = []
    # L3: los modelos vacíos llegan normalizados como "(sin modelo)" desde
    # build_scorecard — la entidad nunca es cadena vacía.
    for group_name in ("by_source", "by_model"):
        for entity, bucket in sorted(scorecard.get(group_name, {}).items()):
            n = bucket.get("n", 0)
            rate = bucket.get("hit_rate_pct")
            if n < MIN_MATURED or rate is None or rate >= HIT_RATE_FLOOR:
                continue
            signals = {
                "type": "SCORECARD_DEGRADATION",
                "group": group_name,
                "entity": entity,
                "hit_rate": round(rate, 1),
                "sample": n,
            }
            created = emit_proposal(
                company=None,
                action="AUDIT_SOURCE",
                reason=(f"hit-rate {rate}% (muestra: {n}) — auditar prompt o filtro cuantitativo"),
                signals=signals,
                group="SCORECARD",
                entity=f"{group_name}:{entity}",
            )
            if not created:
                continue
            label = "la fuente" if group_name == "by_source" else "el modelo"
            proposals.append(
                {
                    "group": group_name,
                    "entity": entity,
                    "hit_rate": rate,
                    "sample": n,
                    "text": (
                        f"⚠️ AUDITORÍA DE PRECISIÓN: {label} `{entity}` presenta un "
                        f"hit-rate del {rate}% (muestra: {n}). Se sugiere auditar el "
                        "prompt o el filtro cuantitativo."
                    ),
                }
            )
    return proposals
