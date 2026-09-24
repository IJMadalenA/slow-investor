"""Tests de la capa determinista DecisionAgent (Fase D2)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx
from pydantic import ValidationError

from apps.core.schemas.decision import Choice, Noul, Score
from apps.core.schemas.extraction import VerdictAnalysis
from apps.core.services import decision as decision_mod
from apps.core.services.decision import (
    DecisionAgent,
    DecisionSchemaError,
    decisions_url,
    require_answer,
)
from apps.supply_chain.services import decision_gates

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"

# Captura literal del probe real (OpenRouter, jev-1.13-20260917, 2026-09-23).
WIRE: dict[str, Any] = {
    "model": "typesafe/jev-1.13-20260917",
    "answers": {
        "is_urgent": {"type": "noul", "noul": 0.98},
        "department": {
            "type": "choice",
            "choice": "billing",
            "probabilities": {"technical": 0.1, "billing": 0.9},
            "confidence": 0.8,
        },
        "severity": {
            "type": "score",
            "score": 1.84,
            "legend": {"0": "Minor", "1": "Major", "2": "Critical"},
            "probabilities": {"0": 0, "1": 0.16, "2": 0.84},
            "confidence": 0.76,
        },
    },
    "usage": {"input_tokens": 383, "output_tokens": 64, "cost": 0.000016086},
    "id": "gen-dec-1790189932-VytVwIriT1Q2IPx39Mt6",
    "provider": "TypeSafe",
}

QUESTIONS = {
    "is_urgent": Noul(instructions="Does the message convey urgency?"),
    "department": Choice(
        instructions="Which team handles it?",
        criteria={"billing": "Payments and refunds", "technical": "Bugs and integrations"},
    ),
    "severity": Score(
        instructions="How severe is the incident",
        criteria=["Minor", "Major", "Critical"],
    ),
}


@pytest.fixture(autouse=True)
def _credentials(settings):
    settings.OPENROUTER_API_KEY = "test-key"
    settings.OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
    settings.OPENROUTER_DECISION_MODEL = "~typesafe/jev-latest"
    settings.DECISION_TIMEOUT = 10


def _agent() -> DecisionAgent:
    return DecisionAgent(retries=2, base_delay=0)


@respx.mock
def test_happy_path_mapea_calibracion_nativa() -> None:
    route = respx.post(DECISIONS_URL).mock(return_value=httpx.Response(200, json=WIRE))
    decision = _agent().decide("payouts fallando", QUESTIONS)

    assert decision.model == "typesafe/jev-1.13-20260917"
    assert decision.provider == "TypeSafe"
    assert require_answer(decision, "is_urgent", "noul").noul == 0.98

    choice = require_answer(decision, "department", "choice")
    assert choice.choice == "billing"
    assert choice.probabilities == {"technical": 0.1, "billing": 0.9}
    assert choice.confidence == 0.8

    score = require_answer(decision, "severity", "score")
    assert score.score == 1.84
    assert score.legend == {"0": "Minor", "1": "Major", "2": "Critical"}
    assert score.confidence == 0.76

    assert decision.cost == pytest.approx(0.000016086)
    assert decision.input_tokens == 383
    assert decision.output_tokens == 64

    sent = json.loads(route.calls[0].request.content)
    assert sent["model"] == "~typesafe/jev-latest"
    assert sent["state"] == "payouts fallando"
    assert sent["questions"]["is_urgent"] == {
        "type": "noul",
        "instructions": "Does the message convey urgency?",
    }
    assert sent["questions"]["department"]["criteria"]["billing"] == "Payments and refunds"
    assert sent["questions"]["severity"]["criteria"] == ["Minor", "Major", "Critical"]


@respx.mock
def test_campo_ausente_detona() -> None:
    wire = {**WIRE, "answers": {"department": WIRE["answers"]["department"]}}
    respx.post(DECISIONS_URL).mock(return_value=httpx.Response(200, json=wire))
    decision = _agent().decide("state", QUESTIONS)
    with pytest.raises(DecisionSchemaError, match="is_urgent"):
        require_answer(decision, "is_urgent", "noul")


@respx.mock
def test_tipo_distinto_al_exigido_detona() -> None:
    respx.post(DECISIONS_URL).mock(return_value=httpx.Response(200, json=WIRE))
    decision = _agent().decide("state", QUESTIONS)
    with pytest.raises(DecisionSchemaError, match="se exigía noul"):
        require_answer(decision, "department", "noul")


@pytest.mark.parametrize(
    "body",
    [
        {"foo": "bar"},
        {"answers": {}},
        {"answers": "basura"},
        [1, 2, 3],
        "texto",
    ],
)
@respx.mock
def test_prosa_corrupta_o_cuerpo_hostil_detona(body) -> None:
    respx.post(DECISIONS_URL).mock(return_value=httpx.Response(200, json=body))
    with pytest.raises(DecisionSchemaError):
        _agent().decide("state", QUESTIONS)


@respx.mock
def test_esquema_interno_corrupto_detona() -> None:
    wire = {**WIRE, "answers": {"is_urgent": {"type": "noul", "noul": 7.5}}}
    respx.post(DECISIONS_URL).mock(return_value=httpx.Response(200, json=wire))
    with pytest.raises(DecisionSchemaError):
        _agent().decide("state", QUESTIONS)


@respx.mock
def test_timeout_agota_reintentos_y_detona() -> None:
    route = respx.post(DECISIONS_URL).mock(side_effect=httpx.TimeoutException("timeout"))
    with pytest.raises(DecisionSchemaError, match="2 intentos"):
        _agent().decide("state", QUESTIONS)
    assert route.call_count == 2


@respx.mock
def test_provider_caido_agota_reintentos_y_detona() -> None:
    route = respx.post(DECISIONS_URL).mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(DecisionSchemaError):
        _agent().decide("state", QUESTIONS)
    assert route.call_count == 2


@respx.mock
def test_400_del_provider_detona_sin_reintento_de_forma() -> None:
    route = respx.post(DECISIONS_URL).mock(
        return_value=httpx.Response(400, json={"error": {"message": "decisions model"}})
    )
    with pytest.raises(DecisionSchemaError):
        _agent().decide("state", QUESTIONS)
    assert route.call_count == 2


def test_sin_api_key_detona_sin_tocar_la_red(settings) -> None:
    settings.OPENROUTER_API_KEY = ""
    with pytest.raises(DecisionSchemaError, match="OPENROUTER_API_KEY"):
        _agent().decide("state", QUESTIONS)


def test_estado_o_preguntas_vacias_detonan() -> None:
    with pytest.raises(DecisionSchemaError, match="estado vacío"):
        _agent().decide("   ", QUESTIONS)
    with pytest.raises(DecisionSchemaError, match="ninguna pregunta"):
        _agent().decide("state", {})


@respx.mock
def test_decision_es_inmutable() -> None:
    respx.post(DECISIONS_URL).mock(return_value=httpx.Response(200, json=WIRE))
    decision = _agent().decide("state", QUESTIONS)
    with pytest.raises(ValidationError):
        decision.model = "otro"  # ty: ignore[invalid-assignment]


def test_contratos_de_extraccion_son_inmutables() -> None:
    verdict = VerdictAnalysis(strategic_verdict="HOLD", verdict_rationale="a valor justo")
    with pytest.raises(ValidationError):
        verdict.strategic_verdict = "HIDDEN BUY"
    updated = verdict.model_copy(update={"strategic_verdict": "HIDDEN BUY"})
    assert updated.strategic_verdict == "HIDDEN BUY"
    assert verdict.strategic_verdict == "HOLD"


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        ("https://openrouter.ai/api/v1", "https://openrouter.ai/api/alpha/decisions"),
        ("https://openrouter.ai/api/v1/", "https://openrouter.ai/api/alpha/decisions"),
        ("http://localhost:11434", "http://localhost:11434/alpha/decisions"),
    ],
)
def test_url_de_decisiones_no_hereda_el_v1(base, expected) -> None:
    assert decisions_url(base) == expected


# ------------------------------------------ compuerta de stance (corte S3)


def _gate_decision(choice: str, confidence: float):
    from apps.core.schemas.decision import Answer, FrozenDecision

    return FrozenDecision(
        model="stub",
        answers={
            "decision": Answer(
                type="choice",
                choice=choice,
                probabilities={choice: confidence},
                confidence=confidence,
            )
        },
    )


def _patch_agent(monkeypatch, choice: str, confidence: float) -> None:
    def fake_decide(self, state, questions, *, model=None):
        return _gate_decision(choice, confidence)

    monkeypatch.setattr(decision_mod.DecisionAgent, "decide", fake_decide)


@pytest.mark.django_db
def test_stance_confidente_traslada_el_choice(monkeypatch) -> None:
    _patch_agent(monkeypatch, "CONTRADICT", 0.95)
    stance, decision = decision_gates.classify_stance("q", "s", "g", "devil")
    assert stance == "CONTRADICT"
    assert decision.answers["decision"].choice == "CONTRADICT"


@pytest.mark.django_db
def test_stance_banda_baja_emite_neutral_y_evento(monkeypatch) -> None:
    from apps.core.models import SystemEvent

    _patch_agent(monkeypatch, "CONTRADICT", 0.5)
    stance, _decision = decision_gates.classify_stance("q", "s", "g", "devil", ticker="MSFT")
    assert stance == "NEUTRAL"  # banda de incertidumbre
    ev = SystemEvent.objects.order_by("-created_at").first()
    assert ev is not None
    assert ev.kind == SystemEvent.Kind.LLM
    assert ev.payload["gate"] == "decision-cutoff"
    assert ev.payload["site"] == "stance"
    assert ev.payload["confidence"] == 0.5


@pytest.mark.django_db
def test_stance_fail_loud_sin_fallback(monkeypatch) -> None:
    def fake_decide(self, state, questions, *, model=None):
        raise DecisionSchemaError("esquema corrupto")

    monkeypatch.setattr(decision_mod.DecisionAgent, "decide", fake_decide)
    with pytest.raises(DecisionSchemaError):
        decision_gates.classify_stance("q", "s", "g", "devil")
