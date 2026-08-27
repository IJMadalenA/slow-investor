"""Ingesta de transacciones del Congreso (F56.c): STOCK Act vía Capitol Trades.

API v2 (https://api.capitoltrades.com) — x-api-key en el header. Contrato de
campos esperado y verificado EN VIVO durante el Bloque 4/5 (el schema del
proveedor puede derivar: raw_ref guarda el payload crudo para depurar).

Diseño defensivo de la casa:
- Sin CAPITOL_TRADES_API_KEY → {status: skipped_no_key}, sin red, sin lanzar.
- API caída/timeout → resumen con fallo, sin lanzar.
- txType 'exchange' → descartada en v1 (solo BUY/SELL son la señal).
- politicianName sin match contra el roster → contador, sin inventar filers.
- transaction_id = txId del proveedor, o SHA-1 determinista de la transacción
  como fallback si el id no viene.
"""

from __future__ import annotations

import hashlib
import logging
import os
from datetime import date, timedelta
from typing import Any

import httpx

from apps.whales.models import WatchedFiler

logger = logging.getLogger(__name__)

API_BASE = "https://api.capitoltrades.com/v2"
API_KEY_ENV = "CAPITOL_TRADES_API_KEY"
PAGE_SIZE = 100
MAX_PAGES = 3
LOOKBACK_DAYS = 90


def get_api_key() -> str:
    """Clave desde .env/environment — lazy, sin settings acoplados."""
    return os.environ.get(API_KEY_ENV, "").strip()


def _normalize_name(raw: str) -> str:
    """'Nancy  Pelosi' / 'PELOSI, NANCY' → clave de matching casefold."""
    cleaned = raw.casefold().replace(",", " ")
    return " ".join(cleaned.split())


def deterministic_tx_id(parts: list[str]) -> str:
    """SHA-1 determinista cuando el proveedor no trae id estable (56.c)."""
    joined = "|".join(parts).encode()
    return "sha-" + hashlib.sha1(joined).hexdigest()


def map_trade(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Payload crudo v2 → fila normalizada, o None si no es señal v1.

    Tolerante a campos ausentes; descarta exchanges y transacciones sin
    ticker. El txId del proveedor manda; si no viene, SHA-1 determinista.
    """
    tx_type = str(raw.get("txType", "")).strip().lower()
    if tx_type not in ("buy", "sell"):
        return None  # exchange y desconocidos fuera de la señal v1

    issuer = raw.get("issuer") or {}
    ticker = str(issuer.get("tradingSymbol") or "").strip().upper()
    if not ticker:
        return None

    politician = raw.get("politician") or {}
    politician_name = f"{politician.get('firstName', '')} {politician.get('lastName', '')}".strip()
    if not politician_name:
        return None

    tx_id = str(raw.get("txId") or "").strip()
    tx_date = str(raw.get("txDate") or "").strip()
    amount = str(raw.get("amount") or "").strip()
    if not tx_id:
        tx_id = deterministic_tx_id([politician_name, ticker, tx_date, tx_type, amount])

    return {
        "ticker": ticker[:12],
        "company_name": str(issuer.get("issuerName") or "")[:200],
        "side": tx_type.upper(),
        "tx_date": tx_date[:10],
        "filing_date": str(raw.get("filingDate") or "")[:10],
        "amount_range": amount[:64],
        "transaction_id": tx_id,
        "politician_name": politician_name,
        "external_id": str(politician.get("politicianId") or "").strip(),
        "raw": raw,
    }


def fetch_trades(api_key: str, days: int = LOOKBACK_DAYS) -> tuple[list[dict[str, Any]], int]:
    """Trades de los últimos N días, hasta MAX_PAGES páginas. Nunca lanza."""
    start = (date.today() - timedelta(days=max(days, 1))).isoformat()
    rows: list[dict[str, Any]] = []
    try:
        for page in range(1, MAX_PAGES + 1):
            resp = httpx.get(
                f"{API_BASE}/trades",
                params={"startTxDate": start, "pageSize": PAGE_SIZE, "page": page},
                headers={"x-api-key": api_key},
                timeout=30.0,
            )
            resp.raise_for_status()
            batch = resp.json()
            if not isinstance(batch, list) or not batch:
                break
            rows.extend(batch)
            if len(batch) < PAGE_SIZE:
                break
    except Exception:
        logger.warning("Capitol Trades inaccesible — respuesta parcial", exc_info=True)
    return rows, 0


def ingest_politicians(days: int = LOOKBACK_DAYS) -> dict[str, Any]:
    """Ciclo completo: key → fetch → map → match roster → upsert. Nunca lanza."""
    api_key = get_api_key()
    if not api_key:
        logger.warning(
            "%s no configurada: ingesta de políticos omitida (sin coste, sin red)",
            API_KEY_ENV,
        )
        return {"status": "skipped_no_key", "ingested": 0}

    try:
        raw_rows, _ = fetch_trades(api_key, days)
    except Exception:
        # Cazado por test: la red caída no rompe el contrato nunca-lanza.
        logger.warning("fetch de Capitol Trades falló — corrida sin datos", exc_info=True)
        return {
            "status": "fetch_failed",
            "ingested": 0,
            "updated": 0,
            "unknown_politicians": 0,
            "fetched": 0,
        }
    # Dedupe por txId: filas idénticas del proveedor no deben disparar
    # múltiples upserts de la misma fila.
    seen_ids: set[str] = set()
    unique_rows = []
    for raw in raw_rows:
        raw_id = str(raw.get("txId") or "")
        if raw_id and raw_id in seen_ids:
            continue
        seen_ids.add(raw_id)
        unique_rows.append(raw)
    raw_rows = unique_rows
    roster = {
        _normalize_name(f.name): f
        for f in WatchedFiler.objects.filter(kind=WatchedFiler.KIND_POLITICIAN, active=True)
    }

    created = updated = unknown = 0
    for raw in raw_rows:
        mapped = map_trade(raw)
        if mapped is None:
            continue
        key = _normalize_name(mapped.pop("politician_name"))
        filer = roster.get(key)
        if filer is None:
            unknown += 1
            continue
        external_id = mapped.pop("external_id", "")
        if not filer.external_id and external_id:
            filer.external_id = external_id
            filer.save(update_fields=["external_id"])

        _, created_flag = _upsert(filer, mapped)
        if created_flag:
            created += 1
        else:
            updated += 1

    return {
        "status": "ok" if raw_rows else "ok_empty",
        "ingested": created,
        "updated": updated,
        "unknown_politicians": unknown,
        "fetched": len(raw_rows),
    }


def _upsert(filer: WatchedFiler, mapped: dict[str, Any]) -> tuple[Any, bool]:
    from apps.whales.models import FilerTransaction

    raw_ref = mapped.pop("raw", None)
    return FilerTransaction.objects.update_or_create(
        transaction_id=mapped["transaction_id"],
        defaults={
            "filer": filer,
            "ticker": mapped["ticker"],
            "company_name": mapped["company_name"],
            "side": mapped["side"],
            "tx_date": mapped["tx_date"],
            "filing_date": mapped["filing_date"],
            "amount_range": mapped["amount_range"],
            "raw_ref": raw_ref,
        },
    )
