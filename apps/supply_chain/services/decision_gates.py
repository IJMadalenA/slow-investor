"""Compuertas deterministas del VerdictLayer (Fase D3, corte a producción).

Cada compuerta sustituye una clasificación estocástica por un Choice tipado de
Jev. El umbral DECISION_CONFIDENCE_MIN es innegociable: por debajo, la
compuerta devuelve su banda de incertidumbre (UNCERTAIN / NEUTRAL / None) y
deja rastro en SystemEvent. Jev no produce prosa; la prosa sigue siendo
trabajo del GenerativeAgent.
"""

from __future__ import annotations

import logging

from django.conf import settings

from apps.core.schemas.decision import Choice, FrozenDecision
from apps.core.services.decision import Answer, DecisionAgent, require_answer

logger = logging.getLogger(__name__)

# Criterios = doctrina extraída de los prompts del Tribunal. Cada description ES la regla.
CIO_CRITERIA: dict[str, str] = {
    "STRONG_BUY": "Compra excepcional: infravaloración profunda, foso defensivo "
    "evidente y métricas duras a favor; el mercado está ciego al catalizador.",
    "BUY": "Compra: infravaloración clara con fundamental sólida y riesgo controlable.",
    "SPECULATIVE_BUY": "Compra especulativa: la tesis tiene mérito pero incertidumbre "
    "material; solo vigilantía, no posición core.",
    "WEAK_SELL": "Venta débil: el precio excede el valor justo y hay sesgo adverso, "
    "pero no hay ruptura de tesis.",
    "SELL": "Venta: riesgo material o sobrevaluación clara; la relación riesgo/retorno "
    "favorece la salida.",
    "TOXIC": "Venta tóxica: tesis de inversión rota, trampa de valor confirmada; "
    "el capital no debe seguir expuesto.",
    "UNCERTAIN": "Evidencia insuficiente o conflicto irreconciliable entre informes: "
    "incertidumbre epistémica real, no una opinión pesimista.",
}

STANCE_CRITERIA: dict[str, str] = {
    "CONTRADICT": "El informe del Devil contradice datos concretos del informe "
    "cuantitativo (contradicción factual verificable).",
    "SUPPORT": "El informe del Devil refuerza los datos cuantitativos sin afirmar "
    "conflicto con ellos.",
    "NEUTRAL": "El informe aporta perspectiva sin afirmar conflicto factual con los "
    "datos cuantitativos.",
}

STRATEGIC_CRITERIA: dict[str, str] = {
    "HIDDEN BUY": "Proveedor estratégico infravalorado con cuellos de botella "
    "detectados a su favor.",
    "CONTRARIAN SELL": "Sobrevalorada o con riesgo crítico de cadena de suministro expuesto.",
    "HOLD": "Sólida pero cotizando a valor justo; nada nuevo bajo el sol.",
    "FRAGILE ALERT": "Mega-Cap o empresa con dependencia externa peligrosa detectada "
    "en los filings.",
}

# Banda de incertidumbre por compuerta: qué se emite cuando la confianza
# calibrada cae por debajo del suelo. "Preferir no operar antes que mentir".
UNCERTAIN_BAND: dict[str, str] = {
    "cio": "UNCERTAIN",
    "stance": "NEUTRAL",
    "strategic": "",
}


def _emit_uncertainty(site: str, decision: FrozenDecision, chosen: str, ticker: str) -> None:
    """Rastro auditable de la banda incierta. Best-effort: la telemetría nunca
    tumba la decisión (doctrina de _finalize en el radar)."""
    try:
        from apps.core.models import SystemEvent
        from apps.filings.models import Company

        answer = next(iter(decision.answers.values()), None)
        company = Company.objects.filter(ticker=ticker.upper()).first() if ticker else None
        SystemEvent.objects.create(
            company=company,
            kind=SystemEvent.Kind.LLM,
            message=(
                f"compuerta {site}: confianza {answer.confidence if answer else None} "
                f"< {settings.DECISION_CONFIDENCE_MIN} → banda {chosen or 'None'}"
            ),
            payload={
                "gate": "decision-cutoff",
                "site": site,
                "ticker": ticker,
                "chosen": chosen,
                "confidence": answer.confidence if answer else None,
                "probabilities": answer.probabilities if answer else {},
                "floor": settings.DECISION_CONFIDENCE_MIN,
                "model": decision.model,
                "cost": decision.cost,
            },
        )
    except Exception:
        logger.exception("telemetría de banda incierta no persistida (%s)", site)


def _choose(
    site: str, state: str, question: Choice, *, ticker: str = ""
) -> tuple[Answer, FrozenDecision]:
    decision = DecisionAgent().decide(state, {"decision": question})
    return require_answer(decision, "decision", "choice"), decision


def strategic_rationale(chosen: str, answer: Answer, evidence: str = "") -> str:
    """Rationale determinista: Jev no escribe prosa. Frase composed del veredicto,
    la confianza calibrada, el criterio doctrinal dominante y la evidencia cruda."""
    criterion = CIO_CRITERIA.get(chosen, "")
    parts = [
        f"{chosen} (confianza {answer.confidence or 0.0:.2f})",
        criterion or "sin criterio doctrinal dominante",
    ]
    if evidence:
        parts.append(f"Evidencia: {evidence.strip()[:280]}")
    return " · ".join(parts)


def classify_cio_verdict(state: str, *, ticker: str = "") -> tuple[str, FrozenDecision]:
    """Veredicto del CIO/Juez: enum canónico o banda UNCERTAIN. Sustituye el
    regex VERDICT: sobre prosa."""
    answer, decision = _choose(
        "cio",
        state,
        Choice(
            instructions=(
                "Classify the committee's investment decision for this company. "
                "Weigh the analysts' reports and the hard XBRL metrics. "
                "Choose exactly one level."
            ),
            criteria=CIO_CRITERIA,
        ),
        ticker=ticker,
    )
    confidence = answer.confidence or 0.0
    if confidence < settings.DECISION_CONFIDENCE_MIN:
        _emit_uncertainty("cio", decision, UNCERTAIN_BAND["cio"], ticker)
        return UNCERTAIN_BAND["cio"], decision
    return answer.choice or UNCERTAIN_BAND["cio"], decision


def classify_stance(
    quant: str, supply: str, geo: str, devil: str, *, ticker: str = ""
) -> tuple[str, FrozenDecision]:
    """Stance del Devil sobre los datos del Quant. Sustituye el campo 'stance'
    autodeclarado en el JSON generativo. Estado = el material que el Devil vio
    (quant/supply/geo) + su propio informe, purificado de directivas de formato.
    """
    state = (
        f"=== INFORME CUANTITATIVO ===\n{quant}\n\n"
        f"=== INFORME DE CADENA DE SUMINISTRO ===\n{supply}\n\n"
        f"=== INFORME GEOPOLÍTICO ===\n{geo}\n\n"
        f"=== INFORME DEL DEVIL ===\n{devil}"
    )
    answer, decision = _choose(
        "stance",
        state,
        Choice(
            instructions=(
                "Does the Devil's report assert a factual conflict with the "
                "Quant's data, support it, or neither? Choose exactly one."
            ),
            criteria=STANCE_CRITERIA,
        ),
        ticker=ticker,
    )
    confidence = answer.confidence or 0.0
    if confidence < settings.DECISION_CONFIDENCE_MIN:
        _emit_uncertainty("stance", decision, UNCERTAIN_BAND["stance"], ticker)
        return UNCERTAIN_BAND["stance"], decision
    return answer.choice or UNCERTAIN_BAND["stance"], decision


def classify_strategic_verdict(
    state: str, *, ticker: str = ""
) -> tuple[str | None, FrozenDecision]:
    """Veredicto estratégico del 10-K. None = banda incierta (sin banda canónica)."""
    answer, decision = _choose(
        "strategic",
        state,
        Choice(
            instructions=(
                "Classify the strategic verdict for this company from the 10-K "
                "excerpts and XBRL metrics. Choose exactly one."
            ),
            criteria=STRATEGIC_CRITERIA,
        ),
        ticker=ticker,
    )
    confidence = answer.confidence or 0.0
    if confidence < settings.DECISION_CONFIDENCE_MIN:
        _emit_uncertainty("strategic", decision, UNCERTAIN_BAND["strategic"], ticker)
        return None, decision
    return answer.choice, decision
