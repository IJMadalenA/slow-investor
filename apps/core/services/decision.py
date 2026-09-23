"""DecisionAgent — capa determinista vía OpenRouter (Fase D2).

Conducto único: OpenRouter `/api/alpha/decisions` (endpoint propio de modelos
de decisión; chat/completions los rechaza explícitamente). Jev responde con
estructura tipada nativa — noul/choice/score con probabilidades y confianza
calibradas — sin prosa. Doctrina fail-loud: cualquier fallo de transporte,
timeout, cuerpo corrupto o campo ausente detona DecisionSchemaError. Jamás
existe fallback a prosa generativa: sustituir determinismo por estocástico
en runtime es la herejía que este decreto extirpa.
"""

from __future__ import annotations

import logging
import time

import httpx
from django.conf import settings

from apps.core.schemas.decision import Answer, FrozenDecision, Question

logger = logging.getLogger(__name__)

DECISIONS_PATH = "/alpha/decisions"


def decisions_url(base_url: str) -> str:
    """Raíz de la API sin el sufijo /v1 + /alpha/decisions.

    settings.OPENROUTER_BASE_URL apunta a /api/v1 (chat/completions); los
    modelos de decisión cuelgan de /api/alpha/decisions y NO aceptan /v1.
    """
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[: -len("/v1")]
    return f"{root}{DECISIONS_PATH}"


class DecisionSchemaError(RuntimeError):
    """Fallo innegociable de la capa de decisión (transporte o forma)."""


class DecisionAgent:
    """Cliente de decisiones deterministas. Sin estado entre llamadas."""

    def __init__(
        self,
        *,
        model: str | None = None,
        timeout: int | None = None,
        retries: int = 2,
        base_delay: float = 0.5,
    ) -> None:
        self.model = model
        self.timeout = timeout or settings.DECISION_TIMEOUT
        self.retries = retries
        self.base_delay = base_delay

    def decide(
        self,
        state: str,
        questions: dict[str, Question],
        *,
        model: str | None = None,
    ) -> FrozenDecision:
        """Pregunta tipada a Jev y devuelve la decisión inmutable.

        questions: dict nombre→pregunta; todas viajan en la MISMA llamada
        (batching: 12.2x más barato y 10x más rápido que llamadas sueltas).
        """
        api_key = settings.OPENROUTER_API_KEY
        if not api_key:
            raise DecisionSchemaError("OPENROUTER_API_KEY no configurada")
        if not state.strip():
            raise DecisionSchemaError("estado vacío para la decisión")
        if not questions:
            raise DecisionSchemaError("ninguna pregunta tipada en la decisión")
        url = decisions_url(settings.OPENROUTER_BASE_URL)
        payload = {
            "model": model or self.model or settings.OPENROUTER_DECISION_MODEL,
            "state": state,
            "questions": {name: question.to_wire() for name, question in questions.items()},
        }
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        last_exc: Exception | None = None
        for attempt in range(self.retries):
            try:
                resp = httpx.post(url, headers=headers, json=payload, timeout=self.timeout)
                resp.raise_for_status()
                return FrozenDecision.from_wire(resp.json())
            except (httpx.HTTPError, ValueError) as exc:
                # ValidationError de Pydantic hereda de ValueError.
                last_exc = exc
                logger.warning("decision attempt %d/%d failed: %s", attempt + 1, self.retries, exc)
                if attempt + 1 < self.retries:
                    time.sleep(self.base_delay * (2**attempt))
        raise DecisionSchemaError(
            f"decisión fallida tras {self.retries} intentos: {last_exc}"
        ) from last_exc


def require_answer(decision: FrozenDecision, name: str, kind: str) -> Answer:
    """Extrae una respuesta exigiendo el tipo pedido. Aborta si falta o no casa."""
    answer = decision.answers.get(name)
    if answer is None:
        raise DecisionSchemaError(f"decisión sin respuesta '{name}'")
    if answer.type != kind:
        raise DecisionSchemaError(f"respuesta '{name}' es {answer.type}, se exigía {kind}")
    return answer
