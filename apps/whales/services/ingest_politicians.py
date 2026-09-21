"""Ingesta de transacciones del Congreso (F56.c): STOCK Act vía Capitol Trades.

API v2 (https://api.capitoltrades.com) — x-api-key en el header. Contrato de
campos esperado y verificado EN VIVO durante el Bloque 4/5 (el schema del
proveedor puede derivar: raw_ref guarda el payload crudo para depurar).

Diseño defensivo de la casa:
- Scraper caído / feed sin filas → fetch_failed, sin lanzar.
- txType 'exchange' → descartada en v1 (solo BUY/SELL son la señal).
- politicianName sin match contra el roster → contador, sin inventar filers.
- transaction_id = txId del proveedor, o SHA-1 determinista de la transacción
  como fallback si el id no viene.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from apps.whales.models import FilerTransaction, WatchedFiler

logger = logging.getLogger(__name__)

PAGE_SIZE = 100
MAX_PAGES = 3
LOOKBACK_DAYS = 90


def _normalize_name(raw: str) -> str:
    """'Nancy  Pelosi' / 'PELOSI, NANCY' → clave de matching casefold."""
    cleaned = raw.casefold().replace(",", " ")
    return " ".join(cleaned.split())


def deterministic_tx_id(parts: list[str]) -> str:
    """SHA-1 determinista cuando el proveedor no trae id estable (56.c)."""
    joined = "|".join(parts).encode()
    return "sha-" + hashlib.sha1(joined).hexdigest()


def map_trade(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Payload crudo del feed interno → fila normalizada, o None si no es señal.

    Schema real verificado contra el BFF (56.c-v2, live):
    - txType lowercase: 'sell' / 'purchase' (buy) — otros tipos fuera.
    - issuer.issuerTicker llega con sufijo de mercado: 'TKNO:US' → 'TKNO'.
    - politician.firstName/lastName; owner ('spouse'/'self') va en raw_ref.
    - txDate fecha de transacción; pubDate fecha de publicación (filing).
    - value numérico (techo del tramo) → se formatea como tramo legal.
    - _txId es el id estable del proveedor; fallback SHA-1 determinista.
    """
    tx_type = str(raw.get("txType", "")).strip().lower()
    if tx_type in ("buy", "purchase"):
        side = "BUY"
    elif tx_type == "sell":
        side = "SELL"
    else:
        return None  # exchange y desconocidos fuera de la señal v1

    issuer = raw.get("issuer") or {}
    ticker = str(issuer.get("issuerTicker") or "").split(":")[0].strip().upper()
    if not ticker:
        return None

    politician = raw.get("politician") or {}
    politician_name = f"{politician.get('firstName', '')} {politician.get('lastName', '')}".strip()
    if not politician_name:
        return None

    tx_date = str(raw.get("txDate") or "").strip()[:10]
    if not tx_date:
        return None
    filing_date = str(raw.get("pubDate") or "").strip()[:10]

    tx_id = str(raw.get("_txId") or "").strip()
    value = raw.get("value")
    amount_range = f"${value:,.0f}" if isinstance(value, (int, float)) else str(value or "")[:64]
    if not tx_id:
        tx_id = deterministic_tx_id([politician_name, ticker, tx_date, tx_type, amount_range])

    return {
        "ticker": ticker[:12],
        "company_name": str(issuer.get("issuerName") or "")[:200],
        "side": side,
        "tx_date": tx_date,
        "filing_date": filing_date,
        "amount_range": amount_range,
        "transaction_id": tx_id,
        "politician_name": politician_name,
        "external_id": str(politician.get("_politicianId") or "").strip(),
        "raw": raw,
    }


def ingest_politicians(days: int = LOOKBACK_DAYS, pages: int = MAX_PAGES) -> dict[str, Any]:
    """Ciclo completo: scraper → map → match roster → upsert. Nunca lanza."""
    from apps.whales.services.scrapers.capitol_trades import scrape_capitol_trades

    raw_rows: list[dict[str, Any]] = []
    failed = False
    for page in range(1, max(1, min(pages, 50)) + 1):
        try:
            rows = scrape_capitol_trades(page=page, page_size=PAGE_SIZE)
        except Exception:
            # Defensa en profundidad: el scraper ya es never-lanza por sí mismo.
            logger.warning("scraper lanzó excepción — trato la página como fallida", exc_info=True)
            failed = True
            break
        if rows is None:
            failed = True
            break
        raw_rows.extend(rows)
        if len(rows) < PAGE_SIZE:
            break  # página corta: no hay más datos

    if not raw_rows:
        logger.warning("scraper de Capitol Trades sin filas — corrida sin datos")
        return {
            "status": "fetch_failed" if failed else "ok_empty",
            "ingested": 0,
            "updated": 0,
            "unknown_politicians": 0,
            "fetched": 0,
        }

    # Dedupe por transaction_id: filas idénticas del proveedor no deben
    # disparar múltiples upserts de la misma fila.
    seen_ids: set[str] = set()
    mapped_rows: list[dict[str, Any]] = []
    for raw in raw_rows:
        mapped = map_trade(raw)
        if mapped is None:
            continue
        if mapped["transaction_id"] in seen_ids:
            continue
        seen_ids.add(mapped["transaction_id"])
        mapped_rows.append(mapped)

    filers = WatchedFiler.objects.filter(kind=WatchedFiler.KIND_POLITICIAN, active=True)
    roster_by_id = {f.external_id: f for f in filers if f.external_id}
    roster_by_name = {_normalize_name(f.name): f for f in filers}
    # 56.c-v3: fallback por apellido — el feed usa variantes de nombre
    # ("David" vs "Dave" McCormick) y a veces envía politicianId=None.
    lastname_counts: dict[str, int] = {}
    for name in roster_by_name:
        lastname_counts[name.split()[-1]] = lastname_counts.get(name.split()[-1], 0) + 1
    roster_by_lastname = {
        lastname: roster_by_name[name]
        for name, lastname in ((name, name.split()[-1]) for name in roster_by_name)
        if lastname_counts[lastname] == 1
    }

    created = updated = unknown = 0
    focus_signals: list[FilerTransaction] = []
    for mapped in mapped_rows:
        external_id = mapped.pop("external_id", "")
        key = _normalize_name(mapped.pop("politician_name"))
        # 56.e.3: el politicianId del proveedor es la clave primaria de match
        # (asignado desde el seed); el nombre normalizado queda como fallback,
        # y el apellido como último recurso si es único en el roster (56.c-v3:
        # el feed rota entre "David" y "Dave" McCormick con politicianId None).
        filer = (
            roster_by_id.get(external_id)
            or roster_by_name.get(key)
            or (
                roster_by_lastname.get(key.split()[-1])
                if key.split()[-1] in roster_by_lastname
                else None
            )
        )
        if filer is None:
            unknown += 1
            continue
        if not filer.external_id and external_id:
            filer.external_id = external_id
            filer.save(update_fields=["external_id"])

        row, created_flag = _upsert(filer, mapped)
        if created_flag:
            created += 1
            if getattr(filer, "focus", False):
                focus_signals.append(row)
        else:
            updated += 1

    _notify_focus(focus_signals)

    return {
        "status": "ok",
        "ingested": created,
        "updated": updated,
        "unknown_politicians": unknown,
        "fetched": len(raw_rows),
    }


def _notify_focus(signals: list[FilerTransaction]) -> None:
    """Digest Telegram de los trades NUEVOS del tier focus (Fase 1).

    Best-effort (L5-2): cualquier fallo se traga con warning — la alerta
    jamás rompe la ingesta. Sin señales, cero mensaje (doctrina silencio).
    """
    if not signals:
        return
    from apps.core.services.alerts import send_telegram_alert

    lines = [f"🐘 POLÍTICOS FOCUS ({len(signals)} señales)"]
    for tx in sorted(signals, key=lambda t: t.filing_date, reverse=True):
        filer = tx.filer
        badge = (filer.party or "").strip()
        where = f" ({badge}-{filer.state})" if badge and filer.state else ""
        icon = "🟢" if tx.side == "BUY" else "🔴"
        lines.append(
            f"{icon} {tx.side} {tx.ticker} · {filer.name}{where} · "
            f"{tx.amount_range} · tx {tx.tx_date} · filing {tx.filing_date}"
        )
    try:
        send_telegram_alert("\n".join(lines))
    except Exception:
        logger.warning("digest focus no entregado", exc_info=True)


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
