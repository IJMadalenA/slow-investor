"""Cliente openbb con cache y reintentos.

ponytail: cache global de Django (LocMem en dev, DB en prod) y reintentos
a ciegas sobre GETs idempotentes. Si se necesita cache compartida entre
procesos o diferenciación por status code (429 vs 5xx), subir a Redis.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from django.core.cache import cache

logger = logging.getLogger(__name__)


class UpstreamError(Exception):
    """El fetch falló tras todos los reintentos."""


class PayloadInvalidError(Exception):
    """El fetcher devolvió None."""


def fetch_cached[T](
    cache_key: str,
    fetcher: Callable[[], T],
    *,
    ttl: int = 3600,
    retries: int = 3,
    base_delay: float = 1.0,
) -> T:
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            payload = fetcher()
        except Exception as exc:
            last_exc = exc
            logger.warning("openbb fetch failed (attempt %d/%d): %s", attempt + 1, retries, exc)
            time.sleep(base_delay * (2**attempt))
            continue
        if payload is None:
            raise PayloadInvalidError(f"fetcher returned None for cache key {cache_key}")
        cache.set(cache_key, payload, ttl)
        return payload
    raise UpstreamError(f"fetch failed after {retries} attempts for {cache_key}") from last_exc
