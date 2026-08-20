"""Ingesta offline del mapa de entidades SEC (F33).

company_tickers_exchange.json (gratis, sin key): ticker -> cik/name/exchange
para todo el universo SEC. Un único fetch cacheado 7 días sustituye la
dependencia per-ticker de FMP (rate-limited) para rellenar metadatos.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

from apps.core.services.client import fetch_cached
from apps.filings.models import Company
from apps.filings.services.document import SEC_USER_AGENT

logger = logging.getLogger(__name__)

SEC_ENTITIES_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
MAP_TTL = 60 * 60 * 24 * 7  # 7 días


@dataclass(frozen=True)
class EntityEntry:
    name: str
    cik: str
    exchange: str


def fetch_entity_map() -> dict[str, EntityEntry]:
    """Mapa ticker -> EntityEntry de SEC. Lanza UpstreamError si el fetch agota reintentos."""

    def fetcher() -> dict[str, EntityEntry]:
        resp = httpx.get(SEC_ENTITIES_URL, headers=SEC_USER_AGENT, timeout=30)
        resp.raise_for_status()
        raw: dict[str, Any] = resp.json()
        out: dict[str, EntityEntry] = {}
        for item in raw.values():
            ticker = str(item.get("ticker") or "").strip().upper()
            if not ticker or len(ticker) > 16:
                continue
            out[ticker] = EntityEntry(
                name=str(item.get("name") or item.get("title") or "")[:255],
                cik=str(item.get("cik") or "").zfill(10)[:10],
                exchange=str(item.get("exchange") or "")[:16],
            )
        return out

    return fetch_cached("sec:company_tickers_exchange_map", fetcher, ttl=MAP_TTL)


def sync_companies(entities: dict[str, EntityEntry], *, create_missing: bool) -> tuple[int, int]:
    """Rellena SOLO campos vacíos de Company (bulk). Devuelve (updated, created).

    Nunca sobrescribe metadatos ya poblados (FMP enriquece con sector/sic
    de mayor calidad). create_missing inserta el resto del mapa con
    bulk_create(ignore_conflicts) para mantener la idempotencia.
    """
    existing = list(Company.objects.all())
    seen: set[str] = set()
    changed: list[Company] = []
    for company in existing:
        seen.add(company.ticker)
        entry = entities.get(company.ticker)
        if entry is None:
            continue
        touched = False
        for field in ("name", "cik", "exchange"):
            if not getattr(company, field):
                setattr(company, field, getattr(entry, field))
                touched = True
        if touched:
            changed.append(company)
    updated = len(changed)
    if changed:
        Company.objects.bulk_update(changed, ["name", "cik", "exchange"])
    created = 0
    if create_missing:
        missing = [
            Company(ticker=ticker, name=e.name, cik=e.cik, exchange=e.exchange)
            for ticker, e in entities.items()
            if ticker not in seen
        ]
        created = len(missing)
        if missing:
            Company.objects.bulk_create(missing, ignore_conflicts=True, batch_size=1000)
    return updated, created
