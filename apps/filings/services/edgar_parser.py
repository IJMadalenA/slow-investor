"""Extractor EDGAR 10-K (F31.1): reutiliza document.py y persiste Filing10K.

El pipeline probado (fetch EDGAR con UA institucional → strip HTML → sanitizar
→ reverse-scan de headings → caché FilingDocument) vive en document.py; aquí
solo se orquesta y se persisten los 4 items cualitativos.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from apps.filings.models import Company, Filing10K
from apps.filings.services.document import FilingNotFoundError, get_latest_annual_context

logger = logging.getLogger(__name__)

SEC_POLITENESS_DELAY = 0.2  # SEC permite hasta 10 req/s; 1 fetch nunca se acerca.


def extract_10k(ticker: str, *, fetcher: Callable[[str], str] | None = None) -> Filing10K:
    """Último 10-K del ticker: extrae Items 1/1A/3/7 y persiste (upsert)."""
    symbol = ticker.upper().strip()
    time.sleep(SEC_POLITENESS_DELAY)
    ctx = get_latest_annual_context(symbol, fetcher=fetcher)
    company = Company.objects.filter(ticker=ctx.ticker).first()
    if company is None:
        raise FilingNotFoundError(ctx.ticker)
    record, _ = Filing10K.objects.update_or_create(
        company=company,
        accession_number=ctx.accession_number,
        defaults={
            "filing_date": ctx.filing_date,
            "item_1_text": ctx.sections.get("business", ""),
            "item_1a_text": ctx.sections.get("risk_factors", ""),
            "item_3_legal": ctx.sections.get("legal_proceedings", ""),
            "item_7_mda": ctx.sections.get("mda", ""),
        },
    )
    for key, value in ctx.sections.items():
        if not value.strip():
            logger.warning("%s: sección %s vacía", symbol, key)
    return record
