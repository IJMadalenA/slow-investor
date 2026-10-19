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
# sec: fair-access de data.sec.gov (~10 req/s con UA válida) — el sweep con 5
# workers lo tripó (849 fallos el 1-2 oct). Inference por prefijo de cache_key
# en fetch_cached: openbb:sec:* (openbb provider) y sec:* (httpx directo).
RATE_LIMIT_DELAYS: dict[str, float] = {
    "fmp": 1.5,
    "tiingo": 1.2,
    "alpha_vantage": 12.0,
    "sec": 0.5,
}

# Fase B (B-1): un payload vacío [] se cachea con TTL de protección mínimo —
# evita loops de re-fetch inmediatos en la misma corrida sin perpetuar la
# ausencia: el próximo cron (horas después) re-interroga a la fuente. Un 429
# transitorio que se esconde tras una lista vacía no queda congelado 1h.
EMPTY_RESULT_TTL = 60


def with_delay[T](seconds: float, fetcher: Callable[[], T]) -> Callable[[], T]:
    """Envuelve un fetcher con sleep previo (rate limit del proveedor)."""

    def delayed() -> T:
        time.sleep(seconds)
        return fetcher()

    return delayed


# El congelador de fallos: un endpoint muerto (404 de CIK arqueológico, dominio
# caído) deja de cobrar 3 reintentos + backoff en cada barrido. 24h — un fallo
# transitorio se recupera en la siguiente ronda diaria sin daño (ingesta batch).
FAILURE_CACHE_TTL = 86_400


def _provider_delay(cache_key: str) -> float:
    """Delay previo a la red inferido del prefijo de la cache_key.

    Un solo guard en la función compartida: todo caller futuro de data.sec.gov
    hereda el pacing sin recordar nada (openbb:sec:* vía openbb provider,
    sec:* vía httpx directo).
    """
    if cache_key.startswith(("openbb:sec:", "sec:")):
        return RATE_LIMIT_DELAYS["sec"]
    return 0.0


def fetch_cached[T](
    cache_key: str,
    fetcher: Callable[[], T],
    *,
    ttl: int = 3600,
    retries: int = 3,
    base_delay: float = 1.0,
) -> T:
    frozen = f"{cache_key}:fail"
    if cache.get(frozen):
        raise UpstreamError(f"fetch frozen after recent failure for {cache_key}")
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    delay = _provider_delay(cache_key)
    if delay:
        time.sleep(delay)
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            payload = fetcher()
        except Exception as exc:
            last_exc = exc
            response = getattr(exc, "response", None)
            if getattr(response, "status_code", None) == 404:
                break  # 404 = permanente: reintentar es pagar por nada
            logger.warning("fetch failed (attempt %d/%d): %s", attempt + 1, retries, exc)
            time.sleep(base_delay * (2**attempt))
            continue
        if payload is None:
            raise PayloadInvalidError(f"fetcher returned None for cache key {cache_key}")
        effective_ttl = ttl
        if isinstance(payload, (list, dict, str, tuple)) and not payload:
            effective_ttl = EMPTY_RESULT_TTL
        cache.set(cache_key, payload, effective_ttl)
        return payload
    cache.set(frozen, True, FAILURE_CACHE_TTL)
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
