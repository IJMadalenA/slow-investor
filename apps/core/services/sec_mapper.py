"""Mapeador determinista ticker -> CIK con caché local.

SEC exige User-Agent; sin él responde 403. La caché (data/sec_tickers.json)
se refresca cada 7 días. Ante cualquier fallo (red, parseo, ticker ausente)
se degrada al símbolo original: nunca lanza.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
CACHE_PATH = Path(__file__).resolve().parents[3] / "data" / "sec_tickers.json"
CACHE_TTL = 60 * 60 * 24 * 7  # 7 días
USER_AGENT = "SlowInvestor slowinvestor@example.com"


def _download() -> dict[str, str]:
    resp = httpx.get(SEC_TICKERS_URL, headers={"User-Agent": USER_AGENT}, timeout=30)
    resp.raise_for_status()
    payload = resp.json()
    return {entry["ticker"].upper(): str(entry["cik_str"]).zfill(10) for entry in payload.values()}


def load_sec_tickers() -> dict[str, str]:
    """Mapa ticker -> CIK (10 dígitos). Caché en disco, re-descarga cada 7 días."""
    if CACHE_PATH.exists() and time.time() - CACHE_PATH.stat().st_mtime < CACHE_TTL:
        try:
            raw = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw:
                return raw
        except (OSError, json.JSONDecodeError):
            logger.warning("caché de tickers SEC corrupta, re-descargando")
    try:
        mapping = _download()
    except Exception:
        logger.warning("no se pudo descargar company_tickers.json", exc_info=True)
        return {}
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(mapping), encoding="utf-8")
    except OSError:
        logger.warning("no se pudo escribir la caché de tickers SEC", exc_info=True)
    return mapping


def ticker_to_cik(symbol: str) -> str:
    """CIK de 10 dígitos para el símbolo, o el símbolo original si no hay mapa."""
    return load_sec_tickers().get(symbol.upper(), symbol.upper())
