"""Precios OpenRouter y coste por uso (Fase 3: cap de $0,02 por señal)."""

from __future__ import annotations

import time

import httpx
from django.conf import settings

_CACHE: dict[str, dict[str, float]] = {}
_FAILED_AT: float | None = None
_FAILURE_TTL = 300.0


def fetch_pricing() -> dict[str, dict[str, float]]:
    """USD por token. Caché de proceso; vacío si OpenRouter no responde."""
    global _FAILED_AT
    if _CACHE:
        return _CACHE
    if _FAILED_AT is not None and time.monotonic() - _FAILED_AT < _FAILURE_TTL:
        return {}
    try:
        response = httpx.get(
            f"{settings.OPENROUTER_BASE_URL}/models",
            headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"},
            timeout=30,
        )
        response.raise_for_status()
    except Exception:
        _FAILED_AT = time.monotonic()
        return {}
    for item in response.json().get("data", []):
        pricing = item.get("pricing") or {}
        if item.get("id") and pricing:
            _CACHE[item["id"]] = {
                "prompt": float(pricing.get("prompt", 0)),
                "completion": float(pricing.get("completion", 0)),
                "cache_read": float(pricing.get("input_cache_read", 0)),
            }
    return _CACHE


def usage_cost(records: list[dict]) -> float:
    """Coste total en USD de los registros de `collect_usage`."""
    pricing = fetch_pricing()
    total = 0.0
    for record in records:
        usage = record.get("usage") or {}
        price = pricing.get(record.get("model") or "")
        if not price:
            continue
        prompt_tokens = float(usage.get("prompt_tokens", 0))
        cached = float((usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0))
        # prompt_tokens ya incluye los cacheados: no cobrarlos dos veces.
        total += max(prompt_tokens - cached, 0.0) * price["prompt"]
        total += cached * price["cache_read"]
        total += float(usage.get("completion_tokens", 0)) * price["completion"]
    return total
