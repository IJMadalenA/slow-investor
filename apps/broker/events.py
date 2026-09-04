"""Registro de errores del brazo de ejecución con dedup de ledger.

Doctrina de la casa (Fase 57-B): mismas condiciones → misma huella → jamás
se re-alerta. Sin esto, un cron de 15 min con una póliza persistentemente
rota infla el ledger a 96 eventos/día (y 106 de golpe si falla el batch).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from django.db import IntegrityError, transaction

from apps.core.models import SystemEvent


def _fingerprint(parts: dict[str, Any]) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:12]


def record_error(
    *,
    company: Any | None,
    ticker: str,
    blueprint_id: Any | None,
    step: str,
    exc: Exception,
) -> bool:
    """Evento ERROR con dedup: mismo póliza+step+error = un solo evento.
    Devuelve True si el evento es nuevo (el llamador lo cuenta)."""
    detail = str(exc)[:500]
    key = f"BROKER:{ticker}:{step}:{_fingerprint({'detail': detail})}"
    try:
        with transaction.atomic():
            SystemEvent.objects.create(
                kind=SystemEvent.Kind.ERROR,
                company=company,
                dedup_key=key,
                message=f"{ticker}: fallo en {step} — {detail}",
                payload={
                    "ticker": ticker,
                    "blueprint": str(blueprint_id) if blueprint_id else None,
                    "step": step,
                    "detail": detail,
                },
            )
        return True
    except IntegrityError:
        return False  # ya está en el ledger: la tormenta se corta aquí


def record_event(
    *,
    kind: str,
    company: Any | None,
    message: str,
    payload: dict[str, Any],
    dedup_key: str | None = None,
) -> bool:
    """Evento con dedup explícito (para rollbacks y agregados de batch)."""
    try:
        with transaction.atomic():
            SystemEvent.objects.create(
                kind=kind, company=company, message=message, payload=payload, dedup_key=dedup_key
            )
        return True
    except IntegrityError:
        return False
