"""Sync Teable → portfolio_position (F54.quater).

Teable CE no puede montar la Postgres compartida como tablas vivas (respuesta
oficial del equipo), así que la integración va por su API REST: el usuario
registra trades manualmente en la tabla "Positions" del base "Portfolio" y
este servicio hace upsert en el modelo Position de Django.

Vía única compartida por CLI (sync_teable_positions) y endpoint n8n
(POST /api/v1/portfolio/sync-teable). Upsert determinista por
(ticker, entry_date): editar precio/shares de un lote en Teable actualiza la
fila; no duplica.

ponytail: teable record id no se persiste en Position (evita migración) —
la clave (ticker, fecha de entrada) es suficiente para lotes DCA. Si algún
día el usuario registra 2 lotes del mismo ticker el mismo día, migrar a un
campo external_id.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import requests
from django.conf import settings
from django.utils import timezone

from apps.filings.models import Company
from apps.portfolio.models import Position

logger = logging.getLogger("apps")


def _fetch_records(api_url: str, table_id: str, token: str) -> list[dict[str, Any]]:
    """Descarga todos los records de la tabla (paginado)."""
    out: list[dict[str, Any]] = []
    cursor: str | None = None
    headers = {"Authorization": f"Bearer {token}"}
    while True:
        params: dict[str, Any] = {"take": 200}
        if cursor:
            params["skip"] = cursor
        resp = requests.get(
            f"{api_url}/api/table/{table_id}/record", params=params, headers=headers, timeout=30
        )
        resp.raise_for_status()
        data = resp.json()
        out.extend(data.get("records", []))
        cursor = data.get("nextCursor")
        if not cursor:
            return out


def _num(value: Any) -> Decimal:
    return Decimal(str(value))


# TZ del campo Entry Date en Teable (Europe/Madrid): los ISO vienen en UTC y
# tomarse "a secas" desfasan 1 día (2026-08-01 00:00+02 → 2026-07-31T22:00Z).
FIELD_TZ = ZoneInfo("Europe/Madrid")


def _parse_entry_date(raw: Any) -> date | None:
    """Fecha local (lo que el usuario ve en Teable), no el instante UTC crudo."""
    if isinstance(raw, str):
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            return dt.date()
        return dt.astimezone(FIELD_TZ).date()
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    return None


def sync_positions_from_teable(
    api_url: str | None = None, table_id: str | None = None, token: str | None = None
) -> dict[str, Any]:
    """Upsert de las filas de Teable en Position. Requiere Company local (ticker)."""
    api_url = api_url or settings.TEABLE_API_URL
    table_id = table_id or settings.TEABLE_TABLE_ID
    token = token or settings.TEABLE_TOKEN
    if not (table_id and token):
        return {"ok": False, "error": "TEABLE_TABLE_ID o TEABLE_TOKEN sin configurar (.env)"}

    records = _fetch_records(api_url, table_id, token)
    created_n = updated_n = skipped_n = 0
    skipped: list[str] = []

    for rec in records:
        fields = rec.get("fields", {})
        ticker = str(fields.get("Ticker") or "").strip().upper()
        if not ticker:
            skipped_n += 1
            skipped.append(f"{rec.get('id')}: sin ticker")
            continue
        company = Company.objects.filter(ticker=ticker).first()
        if company is None:
            skipped_n += 1
            skipped.append(f"{ticker}: empresa no ingerida localmente")
            continue

        try:
            price = _num(fields["Average Buy Price"])
            shares = _num(fields["Shares"])
        except (KeyError, InvalidOperation):
            skipped_n += 1
            skipped.append(f"{ticker}: precio o shares inválidos")
            continue

        entry = _parse_entry_date(fields.get("Entry Date"))
        if entry is None:
            skipped_n += 1
            skipped.append(f"{ticker}: sin fecha de entrada")
            continue

        status = str(fields.get("Status") or "ACTIVE").upper()
        status = Position.Status.ACTIVE if status == "ACTIVE" else Position.Status.CLOSED

        _, was_created = Position.objects.update_or_create(
            company=company,
            entry_date=entry,
            defaults={
                "average_buy_price": price,
                "shares": shares,
                "status": status,
            },
        )
        if was_created:
            created_n += 1
        else:
            updated_n += 1

    logger.info(
        "sync teable: %s creadas, %s actualizadas, %s descartadas",
        created_n,
        updated_n,
        skipped_n,
    )
    return {
        "ok": True,
        "created": created_n,
        "updated": updated_n,
        "skipped": skipped_n,
        "skipped_detail": skipped,
        "synced_at": timezone.now().isoformat(),
    }
