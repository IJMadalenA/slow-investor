"""Cliente LLM OpenAI-compatible (OpenRouter u Ollama local)."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx
from django.conf import settings

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "deepseek/deepseek-v4-flash"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


class LLMError(RuntimeError):
    """Fallo irrecuperable del cliente LLM (config, upstream o respuesta inválida)."""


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
        "temperature": 0.1,
    }
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            resp = httpx.post(url, headers=headers, json=payload, timeout=timeout)
            resp.raise_for_status()
            body: dict[str, Any] = resp.json()
            content = body["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise ValueError("respuesta LLM no es objeto JSON")
            return parsed
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            json.JSONDecodeError,
            ValueError,
        ) as exc:
            last_exc = exc
            logger.warning("llm attempt %d/%d failed: %s", attempt + 1, retries, exc)
            time.sleep(base_delay * (2**attempt))
    raise LLMError(f"LLM call failed after {retries} attempts") from last_exc
