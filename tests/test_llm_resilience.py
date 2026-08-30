"""Tests de resiliencia LLM y veredicto canónico (Fase E: E-1..E-4)."""

from __future__ import annotations

import httpx
import pytest
import respx
from django.test import override_settings

from apps.supply_chain.services.llm import LLMError, complete_json
from apps.supply_chain.services.tribunal import TribunalError, _parse_cio_output


def _llm_response(content: object) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


SETTINGS = {
    "OPENROUTER_API_KEY": "test-key",
    "OPENROUTER_BASE_URL": "http://llm.test",
    "OPENROUTER_MODEL": "test-model",
}


# --- E-1: JSON envuelto en Markdown ------------------------------------------


@override_settings(**SETTINGS)
def test_complete_json_parses_markdown_fenced_response() -> None:
    """E-1: el modelo envuelve el JSON en fences ```json — se parsea igual."""
    with respx.mock(base_url="http://llm.test") as router:
        router.post("/chat/completions").mock(
            return_value=_llm_response('```json\n{"output": "hola"}\n```')
        )
        assert complete_json("sys", "user") == {"output": "hola"}


@override_settings(**SETTINGS)
def test_complete_json_extracts_object_from_prose() -> None:
    """E-1: prosa alrededor del objeto — el primer bloque {...} balanceado gana."""
    with respx.mock(base_url="http://llm.test") as router:
        router.post("/chat/completions").mock(
            return_value=_llm_response('Claro, aquí va: {"output": "informe"} — cualquier cosa.')
        )
        assert complete_json("sys", "user") == {"output": "informe"}


@override_settings(**SETTINGS)
def test_complete_json_balanced_braces_inside_strings() -> None:
    """E-1: llaves dentro de strings no rompen el balanceo."""
    with respx.mock(base_url="http://llm.test") as router:
        router.post("/chat/completions").mock(
            return_value=_llm_response('{"output": "uso { y } literales"} fin')
        )
        assert complete_json("sys", "user") == {"output": "uso { y } literales"}


# --- E-2: content null y shapes hostiles -------------------------------------


@override_settings(**SETTINGS)
def test_complete_json_null_content_retries_then_llmerror() -> None:
    """E-2: content None → ValueError reintentable, jamás TypeError crudo."""
    with respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(return_value=_llm_response(None))
        with pytest.raises(LLMError):
            complete_json("sys", "user", retries=2, base_delay=0)
        assert route.call_count == 2


@override_settings(**SETTINGS)
def test_complete_json_hostile_shape_retried() -> None:
    """E-2: body sin choices (shape hostil) → TypeError capturado, LLMError."""
    with respx.mock(base_url="http://llm.test") as router:
        router.post("/chat/completions").mock(return_value=httpx.Response(200, json={"oops": 1}))
        with pytest.raises(LLMError):
            complete_json("sys", "user", retries=2, base_delay=0)


@override_settings(**SETTINGS)
def test_complete_json_recovers_after_transient_500() -> None:
    """Regresión: 500 transitorio luego 200 bueno → dict parseado."""
    with respx.mock(base_url="http://llm.test") as router:
        router.post("/chat/completions").mock(
            side_effect=[httpx.Response(500), _llm_response('{"output": "ok"}')]
        )
        assert complete_json("sys", "user", base_delay=0) == {"output": "ok"}


# --- E-4: set canónico de veredictos -----------------------------------------


def test_cio_canonical_verdicts_parse() -> None:
    for verdict in ("STRONG_BUY", "BUY", "SPECULATIVE_BUY", "WEAK_SELL", "SELL", "TOXIC"):
        parsed = _parse_cio_output(f"VERDICT: {verdict}\nRATIONALE: sentencia")
        assert parsed == (verdict, "sentencia")


def test_cio_unparseable_preserved_as_sentinel() -> None:
    """E-4: sin match, UNPARSEABLE se conserva como sentinela auditable."""
    assert _parse_cio_output("el CIO se lió") == ("UNPARSEABLE", "el CIO se lió")


def test_cio_non_canonical_verdict_raises_tribunal_error() -> None:
    """E-4: HOLD/MAYBE/etc → TribunalError pre-persistencia: basura jamás
    entra a la memoria del Tribunal."""
    for verdict in ("HOLD", "MAYBE", "STRONG_BUY_MAYBE", "ACCUMULATE"):
        with pytest.raises(TribunalError):
            _parse_cio_output(f"VERDICT: {verdict}\nRATIONALE: sentencia")
