"""Cliente LLM OpenAI-compatible (OpenRouter u Ollama local)."""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import httpx
from django.conf import settings

logger = logging.getLogger(__name__)

_USAGE: ContextVar[list[dict[str, Any]] | None] = ContextVar("llm_usage", default=None)


@contextmanager
def collect_usage():
    """Acumula usage/coste de todas las llamadas del bloque actual (thread-safe)."""
    records: list[dict[str, Any]] = []
    token = _USAGE.set(records)
    try:
        yield records
    finally:
        _USAGE.reset(token)


class LLMError(RuntimeError):
    """Fallo irrecuperable del cliente LLM (config, upstream o respuesta inválida)."""


def _extract_json(content: str) -> dict[str, Any]:
    """Normaliza la respuesta hostil del modelo (Fase E, E-1).

    Aísla el primer objeto {...} balanceado: tolera fences ```json, prosa
    alrededor y llaves literales dentro de strings. ValueError si no hay
    objeto o no cierra (reintentable dentro del loop de complete_json).
    """
    text = content.strip()
    start = text.find("{")
    if start == -1:
        raise ValueError("respuesta LLM sin objeto JSON")
    depth = 0
    in_string = False
    escaped = False
    end = -1
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                end = index
                break
    if end == -1:
        raise ValueError("respuesta LLM con objeto JSON sin cerrar")
    parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("respuesta LLM no es objeto JSON")
    return parsed


def complete_json(
    system: str,
    user: str,
    *,
    model: str | None = None,
    retries: int = 3,
    base_delay: float = 1.0,
    timeout: int = 300,
) -> dict[str, Any]:
    """POST /chat/completions con response_format json_object. Devuelve dict parseado.

    model: override del settings.OPENROUTER_MODEL (benchmark cross-model).
    cache_control ephemeral: prompt caching de OpenRouter solo cuando base_url
    es OpenRouter (Ollama local no lo soporta).
    """
    api_key = settings.OPENROUTER_API_KEY
    if not api_key:
        raise LLMError("OPENROUTER_API_KEY no configurada")
    base_url = settings.OPENROUTER_BASE_URL
    url = f"{base_url}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    system_message: dict[str, Any] = {"role": "system", "content": system}
    if "openrouter.ai" in base_url:
        system_message["cache_control"] = {"type": "ephemeral"}
    payload = {
        "model": model or settings.OPENROUTER_MODEL,
        "messages": [
            system_message,
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.0,
    }
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            resp = httpx.post(url, headers=headers, json=payload, timeout=timeout)
            resp.raise_for_status()
            body: dict[str, Any] = resp.json()
            collector = _USAGE.get()
            if collector is not None:
                collector.append(
                    {
                        "model": model or settings.OPENROUTER_MODEL,
                        "usage": body.get("usage") or {},
                    }
                )
            content = body["choices"][0]["message"]["content"]
            if content is None or not str(content).strip():
                # Fase E (E-2): content null (refusal/stop de provider) es un
                # fallo reintentable, no una excepción cruda que escape.
                # Diagnóstico S1: registrar la forma real del cuerpo.
                message = body.get("choices", [{}])[0].get("message", {})
                logger.warning(
                    "llm body sin contenido: keys=%s message_keys=%s message=%.240s",
                    list(body),
                    list(message) if isinstance(message, dict) else type(message).__name__,
                    message,
                )
                raise ValueError("respuesta LLM sin contenido")
            return _extract_json(str(content))
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
        ) as exc:
            last_exc = exc
            logger.warning("llm attempt %d/%d failed: %s", attempt + 1, retries, exc)
            time.sleep(base_delay * (2**attempt))
    raise LLMError(f"LLM call failed after {retries} attempts") from last_exc
