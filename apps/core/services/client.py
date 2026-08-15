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


# ponytail: delays por minuto/plan del proveedor. El cap diario lo absorbe la cascada.
RATE_LIMIT_DELAYS: dict[str, float] = {
    "fmp": 1.5,
    "tiingo": 1.2,
    "alpha_vantage": 12.0,
}


def with_delay[T](seconds: float, fetcher: Callable[[], T]) -> Callable[[], T]:
    """Envuelve un fetcher con sleep previo (rate limit del proveedor)."""

    def delayed() -> T:
        time.sleep(seconds)
        return fetcher()

    return delayed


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


def cascade[T](
    providers: list[tuple[str, Callable[[], T]]],
    *,
    log_label: str,
) -> T:
    """Ejecuta fetchers en cascada hasta que uno devuelva payload válido.

    Cada eslabón es una tupla (nombre, fetcher). El fetcher devuelve None
    (o lanza) para pasar al siguiente eslabón. Si todos fallan, lanza
    UpstreamError con el detalle de cada eslabón.
    """
    failures: list[str] = []
    for name, fetcher in providers:
        try:
            payload = fetcher()
        except Exception as exc:
            logger.warning("%s: provider %s falló: %s", log_label, name, exc)
            failures.append(f"{name}: {exc}")
            continue
        if payload is not None:
            return payload
        logger.warning("%s: provider %s devolvió None", log_label, name)
        failures.append(f"{name}: None")
    raise UpstreamError(f"{log_label}: cascade agotada ({'; '.join(failures)})")
