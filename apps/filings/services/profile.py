"""Enriquecimiento de metadatos de Company.

Cascada: FMP profile (premium gratis) -> SEC company_tickers.json (fallback).
Campos rellenados solo si están vacíos. Nunca crash: warning y seguir.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx

from apps.core.services.client import fetch_cached
from apps.filings.services.document import SEC_USER_AGENT

logger = logging.getLogger(__name__)

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
PROFILE_TTL = 60 * 60 * 24 * 7  # 7 días

# ponytail: mitiga el rate-limit por minuto de FMP; el cap diario lo absorbe
# el fallback SEC (gratis) de la cascada.
FMP_REQUEST_DELAY = 1.5


def _fetch_fmp_profile(symbol: str) -> dict[str, str] | None:
    """Profile vía openbb FMP. None si el provider falla o no hay resultados."""
    from openbb import obb

    try:
        from apps.market.services.prices import _ensure_fmp_credentials

        if not _ensure_fmp_credentials():
            logger.warning("FMP profile omitido para %s: FMP_API_KEY sin configurar", symbol)
            return None
        time.sleep(FMP_REQUEST_DELAY)
        result = obb.equity.profile(symbol=symbol, provider="fmp")  # ty: ignore
    except Exception:  # pragma: no cover - openbb excepciones variadas
        logger.warning("FMP profile falló para %s", symbol, exc_info=True)
        return None
    items = getattr(result, "results", None) or []
    if not items:
        return None
    item = dict(items[0])
    return {
        "name": str(item.get("name") or ""),
        "cik": str(item.get("cik") or ""),
        "exchange": str(item.get("stock_exchange") or ""),
        "sic": str(item.get("sic") or ""),
        "sector": str(item.get("sector") or ""),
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
