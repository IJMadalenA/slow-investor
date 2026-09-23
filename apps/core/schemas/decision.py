"""Contratos de la capa de decisión: preguntas tipadas y respuestas inmutables (Fase D2).

Wire format verificado contra OpenRouter /api/alpha/decisions (probe 2026-09-23):
el modelo `~typesafe/jev-latest` resuelve a typesafe/jev-1.13-20260917 y devuelve
    {"model","provider","answers":{nombre:{"type","noul"|"choice","probabilities","confidence"}},
     "usage":{"input_tokens","output_tokens","cost"}}
La calibración nativa (probabilities/confidence) sobrevive al intermediario.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


@dataclass(frozen=True)
class Noul:
    """Predicado booleano. El wire devuelve la probabilidad en [0, 1]."""

    instructions: str

    def to_wire(self) -> dict[str, Any]:
        return {"type": "noul", "instructions": self.instructions}


@dataclass(frozen=True)
class Choice:
    """Clasificación por enum con criterios nombrados. Devuelve probabilidades y confianza."""

    instructions: str
    criteria: dict[str, str]

    def to_wire(self) -> dict[str, Any]:
        return {
            "type": "choice",
            "instructions": self.instructions,
            "criteria": self.criteria,
        }


@dataclass(frozen=True)
class Score:
    """Escala ordinal con leyenda. Devuelve score fraccional, probabilidades y confianza."""

    instructions: str
    criteria: list[str]

    def to_wire(self) -> dict[str, Any]:
        return {
            "type": "score",
            "instructions": self.instructions,
            "criteria": self.criteria,
        }


Question = Noul | Choice | Score


class Answer(BaseModel):
    """Respuesta tipada de una pregunta. Inmutable."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    type: Literal["noul", "choice", "score"]
    noul: float | None = Field(default=None, ge=0.0, le=1.0)
    choice: str | None = None
    score: float | None = None
    legend: dict[str, str] = {}
    probabilities: dict[str, float] = {}
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class FrozenDecision(BaseModel):
    """Decisión completa: respuestas, calibración nativa y coste. Inmutable."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    model: str = ""
    provider: str = ""
    answers: dict[str, Answer]
    cost: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None

    @classmethod
    def from_wire(cls, body: Any) -> FrozenDecision:
        """Mapea el cuerpo crudo de /alpha/decisions. ValueError si la forma no encaja."""
        if not isinstance(body, dict):
            raise ValueError("cuerpo de decisión no es un objeto JSON")
        raw_answers = body.get("answers")
        if not isinstance(raw_answers, dict) or not raw_answers:
            raise ValueError("decisión sin bloque 'answers' utilizable")
        usage = body.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        return cls(
            model=str(body.get("model") or ""),
            provider=str(body.get("provider") or ""),
            answers={str(k): Answer.model_validate(v) for k, v in raw_answers.items()},
            cost=_as_float(usage.get("cost")),
            input_tokens=_as_int(usage.get("input_tokens")),
            output_tokens=_as_int(usage.get("output_tokens")),
        )


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"coste no numérico: {value!r}")
    return float(value)


def _as_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"tokens no numéricos: {value!r}")
    return value
