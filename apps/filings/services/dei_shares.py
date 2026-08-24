"""Shares de portada vía dei:EntityCommonStockSharesOutstanding (SEC XBRL).

F37.1/ONON: los income statements IFRS 20-F a veces no traen ningún campo de
shares; la portada del filing (taxonomía dei) siempre los declara. Fuente
gratuita, sin key y soberana (data.sec.gov), igual que el resto de ingesta.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from apps.core.services.client import fetch_cached
from apps.filings.services.document import SEC_USER_AGENT

logger = logging.getLogger(__name__)

CONCEPT_URL = (
    "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}"
    "/dei/EntityCommonStockSharesOutstanding.json"
)


def _fetch_concept(cik: int) -> dict[str, Any]:
    resp = httpx.get(CONCEPT_URL.format(cik=cik), headers=SEC_USER_AGENT, timeout=30.0)
    resp.raise_for_status()
    return resp.json()


def dei_shares_outstanding(cik: int | str | None) -> float | None:
    """Último valor de shares en portada declarado ante la SEC.

    Nunca lanza: None si no hay CIK, el concepto no existe o el valor es basura.
    El firewall de magnitud sigue decidiendo aguas abajo.
    """
    try:
        normalized = int(str(cik)) if cik else None
    except ValueError:
        return None
    if not normalized:
        return None
    try:
        payload = fetch_cached(
            f"sec:dei_shares:{normalized:010d}", lambda: _fetch_concept(normalized), ttl=86_400
        )
    except Exception:
        logger.warning("dei shares no disponible para CIK %s", normalized, exc_info=True)
        return None
    units = payload.get("units", {}).get("shares", []) if isinstance(payload, dict) else []
    if not units:
        return None
    val = units[-1].get("val")
    if isinstance(val, (int, float)) and 0 < float(val) < float("inf"):
        return float(val)
    return None
