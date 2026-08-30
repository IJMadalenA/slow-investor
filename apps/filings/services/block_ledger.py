"""Ledger de excomunión (Fase 37.2): clasificación y bloqueo de defectos estructurales.

La autopsia F37.1 probó que los fallos SEC del universo son 100% estructurales
(fondos, ETFs, SPACs, trusts, IFRS) — cero rate-limits, cero transitorios.
Clasificar y bloquear evita pagar red en cada batida por lo que nunca tendrá
datos. Los transitorios (rate-limit, timeout) pasan sin bloquear: se reintentan.
"""

from __future__ import annotations

import logging

from apps.filings.models import IngestionBlock

logger = logging.getLogger(__name__)

SEC_VACIO = "SEC_VACIO"
VALIDATION_FAILED = "VALIDATION_FAILED"
NOT_FOUND = "NOT_FOUND"

# Etiquetas del embudo cuya fuente es SEC XBRL; solo estas pueden bloquear.
SEC_LABELS = frozenset({"filings", "financials annual", "10-K context"})


def _http_status(exc: BaseException) -> int | None:
    """status_code del propio exc o de su response HTTP (httpx/requests)."""
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    code = getattr(getattr(exc, "response", None), "status_code", None)
    return code if isinstance(code, int) else None


def classify_failure(exc: BaseException) -> str | None:
    """Inspecciona la cadena de excepciones y devuelve la clase estructural o None.

    Fase B (B-4): el 404 se detecta por status_code HTTP de la causa (el
    walker __cause__ ya recorre la cadena), NO por substring del mensaje —
    "valor 40400 fuera de rango" jamás debe excomulgar un ticker.
    """
    seen: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in seen:
        seen.append(current)
        name = type(current).__name__
        msg = str(current)
        if _http_status(current) == 404:
            return NOT_FOUND
        if name == "EmptyDataError" or "[Empty]" in msg:
            return SEC_VACIO
        if "validations error" in msg:
            return VALIDATION_FAILED
        if name in ("ContentTypeError",):
            return NOT_FOUND
        current = current.__cause__
    return None


def is_blocked(ticker: str) -> bool:
    return IngestionBlock.objects.filter(ticker=ticker.upper()).exists()


def blocked_reason(ticker: str) -> str | None:
    row = IngestionBlock.objects.filter(ticker=ticker.upper()).first()
    return row.reason if row else None


def record_block(ticker: str, reason: str, detail: str = "") -> None:
    """Idempotente: crea o actualiza el defecto estructural del ticker."""
    IngestionBlock.objects.update_or_create(
        ticker=ticker.upper(),
        defaults={"reason": reason, "detail": detail[:500]},
    )
    logger.warning("%s - Bloqueo estructural registrado (%s)", ticker.upper(), reason)


def classify_and_record(ticker: str, label: str, exc: BaseException) -> str | None:
    """Si el fallo es de fuente SEC y clasifica como estructural, lo bloquea."""
    if label not in SEC_LABELS:
        return None
    reason = classify_failure(exc)
    if reason is None:
        return None
    record_block(ticker, reason, f"{label}: {exc}")
    return reason
