"""Enriquecimiento de metadatos de Company.

Cascada: FMP profile (premium gratis) -> SEC company_tickers.json (fallback).
Campos rellenados solo si están vacíos. Nunca crash: warning y seguir.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

from apps.core.services.client import RATE_LIMIT_DELAYS, fetch_cached
from apps.filings.services.document import SEC_USER_AGENT

logger = logging.getLogger(__name__)

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
PROFILE_TTL = 60 * 60 * 24 * 7  # 7 días


def _fetch_fmp_profile(symbol: str) -> dict[str, Any] | None:
    """Profile vía openbb FMP. None si el provider falla o no hay resultados."""
    from openbb import obb

    try:
        from apps.market.services.prices import _ensure_fmp_credentials

        if not _ensure_fmp_credentials():
            logger.warning("FMP profile omitido para %s: FMP_API_KEY sin configurar", symbol)
            return None
        time.sleep(RATE_LIMIT_DELAYS["fmp"])
        result = obb.equity.profile(symbol=symbol, provider="fmp")  # ty: ignore
    except Exception:  # pragma: no cover - openbb excepciones variadas
        logger.warning("FMP profile falló para %s", symbol, exc_info=True)
        return None
    items = getattr(result, "results", None) or []
    if not items:
        return None
    item = dict(items[0])
    market_cap = item.get("marketCap")
    return {
        "name": str(item.get("name") or ""),
        "cik": str(item.get("cik") or ""),
        "exchange": str(item.get("stock_exchange") or ""),
        "sic": str(item.get("sic") or ""),
        "sector": str(item.get("sector") or ""),
        # Fase X: marketCap del perfil como referencia individual del guardián
        # de escala (el modo batch usa dei x precio y jamás toca FMP xN).
        "market_cap": float(market_cap) if market_cap else "",
    }


def _fetch_sec_tickers_map() -> dict[str, dict[str, str]]:
    """Mapa ticker -> {name, cik} del SEC (gratis, sin key). Cacheado 7 días."""

    def fetcher() -> dict[str, dict[str, str]]:
        response = httpx.get(SEC_TICKERS_URL, headers=SEC_USER_AGENT, timeout=30)
        if response.status_code != 200:
            raise RuntimeError(f"SEC company_tickers: HTTP {response.status_code}")
        raw: dict[str, Any] = json.loads(response.text)
        return {
            str(entry["ticker"]).upper(): {
                "name": str(entry.get("title") or ""),
                "cik": str(entry.get("cik_str") or ""),
            }
            for entry in raw.values()
        }

    try:
        return fetch_cached("openbb:sec:company_tickers_map", fetcher, ttl=PROFILE_TTL)
    except Exception:
        logger.warning("SEC company_tickers.json inaccesible", exc_info=True)
        return {}


def fetch_company_profile(ticker: str) -> dict[str, str]:
    """Cascada FMP -> SEC. Devuelve dict con name/cik/exchange/sic/sector (vacíos si falla todo)."""
    symbol = ticker.upper().strip()
    fmp = _fetch_fmp_profile(symbol)
    if fmp and fmp["name"]:
        return fmp
    sec = _fetch_sec_tickers_map().get(symbol)
    if sec:
        return {
            "name": sec["name"],
            "cik": sec["cik"],
            "exchange": "",
            "sic": "",
            "sector": "",
        }
    logger.warning("Sin metadatos para %s ni en FMP ni en SEC", symbol)
    return {"name": "", "cik": "", "exchange": "", "sic": "", "sector": ""}


def enrich_company(company: Any) -> bool:
    """Rellena SOLO campos vacíos. Devuelve True si cambió algo. Nunca lanza."""
    try:
        profile = fetch_company_profile(company.ticker)
    except Exception:
        logger.warning("Enriquecimiento falló para %s", company.ticker, exc_info=True)
        return False
    changed = False
    for field in ("name", "cik", "exchange", "sic", "sector"):
        value = profile.get(field, "")
        if value and not getattr(company, field):
            setattr(company, field, value)
            changed = True
    if changed:
        company.save(update_fields=["name", "cik", "exchange", "sic", "sector"])
    return changed


SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"


def fetch_sic_from_edgar(cik: str | int | None) -> str:
    """SIC del perfil EDGAR (submissions API, gratis y soberana).

    Repara el SIC vacío de la ingesta (lección GS de F57): sin SIC la guard de
    financieras no clasifica y las medianas sectoriales quedan huérfanas.
    Nunca lanza: cadena vacía si no hay CIK, el concepto no existe o falla.
    """
    try:
        normalized = int(str(cik)) if cik else None
    except ValueError:
        return ""
    if not normalized:
        return ""

    def fetcher() -> dict[str, Any]:
        response = httpx.get(
            SUBMISSIONS_URL.format(cik=normalized), headers=SEC_USER_AGENT, timeout=30
        )
        if response.status_code != 200:
            raise RuntimeError(f"SEC submissions: HTTP {response.status_code}")
        return dict(response.json())

    try:
        payload = fetch_cached(f"sec:submissions:{normalized:010d}", fetcher, ttl=PROFILE_TTL)
    except Exception:
        logger.warning("submissions EDGAR inaccesible para CIK %s", normalized, exc_info=True)
        return ""
    sic = payload.get("sic") if isinstance(payload, dict) else None
    return str(sic) if sic else ""


_LEGAL_SUFFIXES = (
    "inc",
    "incorporated",
    "ltd",
    "limited",
    "llc",
    "plc",
    "corp",
    "corporation",
    "co",
    "company",
    "ag",
    "sa",
    "nv",
    "gmbh",
)


def _normalize_title(raw: str) -> str:
    """Normalización mínima para match de títulos SEC (espejo de la de
    discovery: minúsculas, sin puntuación, sin sufijos legales finales)."""
    cleaned = re.sub(r"[^\w\s]", " ", (raw or "").lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    changed = True
    while changed:
        changed = False
        for token in _LEGAL_SUFFIXES:
            if cleaned.endswith(f" {token}"):
                cleaned = cleaned[: -len(token) - 1].strip()
                changed = True
    return cleaned


def resolve_ticker_by_name(name: str) -> str | None:
    """Resuelve un nombre de empresa a ticker vía el mapa SEC ya cacheado
    (Fase W): match exacto del título normalizado, con fallback a contención
    bidireccional SOLO si es única. None si no hay match único: jamás se
    inventa identidad — la ambigüedad es información, no ruido."""
    key = _normalize_title(name)
    if not key:
        return None
    titles = [
        (ticker, _normalize_title(meta.get("name") or ""))
        for ticker, meta in _fetch_sec_tickers_map().items()
    ]
    exact = [t for t, title in titles if title == key]
    if len(exact) == 1:
        return exact[0]
    if exact:  # varios títulos idénticos: ambigüedad real
        return None
    fuzzy = [
        t
        for t, title in titles
        if (key in title or title in key) and min(len(key), len(title)) >= 6
    ]
    return fuzzy[0] if len(fuzzy) == 1 else None
